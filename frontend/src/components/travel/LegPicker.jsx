import { useEffect, useState } from 'react';
import { ArrowUp, Clock, X } from 'lucide-react';

import { reimbursementApi } from '../../services/reimbursementApi';
import { formatWeekdayDate, toIsoDay } from '../../utils/formatters';
import DateInput from '../ui/DateInput';
import { EYEBROW, FIELD } from './TravelRequestFormParts';
import { BUS_TYPES, isJourneyTime, leaveWindowsText, MAX_FLIGHTS, pickedOptions, RANK, TIME_WINDOWS } from './travelRequestView';

/*
 * "Choose your flights" on the travel request form: for each ticketable flight leg, real options
 * from the airline schedules (only classes the traveler is allowed), of which they pick up to three,
 * best first, for the flight agent to book the first one available — or, if none suit, a short
 * note saying what they'd like.
 * A choice per leg is required (the server checks too: travel_request_service.validate_leg_picks).
 * Before anything is searched they choose when they want to leave (one or more time windows);
 * each window is searched on its own, so adding one only searches that window.
 *
 * A place the search doesn't know (e.g. Paradeep) is searched from/to its nearest airports or
 * railway stations; the reply's `nearby` says which, shown above the list.
 *
 * Train and bus legs aren't searched (TimesCard): they say the date and time they can leave after
 * and/or the date and time they need to reach by — at least one, either will do — (and, for a bus,
 * what kind of bus), and whoever books finds one that fits. Trains stopped being searched on
 * 2026-11-23; since 08/12/2026 Leave after / Reach by replace the 6-hour windows, with dates so an
 * overnight journey is clear.
 *
 * `segments`: [{ key, mode, from, to, date, index?, count? }] (index / count: the leg's place in the
 *   whole trip, when only some of its legs are shown);
 * `picks`: { [key]: { time_windows, choice, options, option, note, searched_at, bus_types, leave_after,
 *   reach_by } } — leave_after / reach_by: 'YYYY-MM-DDTHH:MM' (IST);
 * `options`: the picked flights, best first; `option`: the 1st (what a single-choice reader shows).
 * `search`: how a leg is searched — the traveller's own search by default; an IT admin editing
 * someone's request searches in that traveller's classes (keys must then differ from the form's,
 * as results are kept per key).
 */

const defaultSearch = (payload) => reimbursementApi.travelSearchOptions(payload);

const MODE_PLURAL = { FLIGHT: 'flights', TRAIN: 'trains', BUS: 'buses' };
// `${seg.key}|${window}` -> { status, options, classes, searched_at, message } (shared across renders)
const results = new Map();

export const segmentComplete = (seg) => Boolean(seg.mode && seg.from?.trim() && seg.to?.trim() && seg.date);
const sameOption = (a, b) => a.name === b.name && a.number === b.number && a.depart_time === b.depart_time;

// A train or bus journey can't run longer than this (travel_request_service.JOURNEY_MAX_DAYS).
const JOURNEY_MAX_DAYS = 4;
/** 'YYYY-MM-DD' `n` days after an ISO day. */
const addDays = (iso, n) => {
  const [y, m, d] = iso.split('-').map(Number);
  return toIsoDay(new Date(y, m - 1, d + n));
};
/** A stored Leave after / Reach by ('YYYY-MM-DDTHH:MM', or half-filled: 'YYYY-MM-DDT' / 'T19:00') as
 * [date, time]; nothing stored yet → the leg's own date and no time. */
const splitTime = (value, day) => (value == null ? [day, ''] : [String(value).split('T')[0] || '', String(value).split('T')[1] || '']);
// A Leave after / Reach by counts as filled in once it has a time: its date box starts on the leg's
// date anyway. A date with no time is sent as it is and the server ignores it too.
const hasTime = (value) => Boolean(String(value || '').split('T')[1]);
/** A pick made before 08/12/2026: time windows, no Leave after / Reach by. Kept as it is until changed. */
const olderTimes = (pick) => !pick?.leave_after && !pick?.reach_by && Boolean(pick?.time_windows?.length);

/**
 * What's wrong with a train or bus leg's Leave after / Reach by ('' when nothing is) — the same
 * checks as the server (travel_request_service._journey_times). `day`: the leg's travel date.
 */
export function journeyProblem(pick, day) {
  const leave = pick?.leave_after;
  const reach = pick?.reach_by;
  const leaveSet = hasTime(leave);
  const reachSet = hasTime(reach);
  // One of the two is needed; either will do (user, 08/12/2026).
  if (!leaveSet && !reachSet) return 'Fill in Leave after or Reach by (or both)';
  if (leaveSet && !isJourneyTime(leave)) return 'Choose a date for Leave after';
  if (reachSet && !isJourneyTime(reach)) return 'Choose a date for Reach by';
  const legDay = (day || '').slice(0, 10);
  if (leaveSet && legDay && (leave.slice(0, 10) < legDay || leave.slice(0, 10) > addDays(legDay, 1))) {
    return `Leave after should be on ${formatWeekdayDate(legDay)} (the travel date) or the day after`;
  }
  if (leaveSet && reachSet) {
    // Both read 'YYYY-MM-DDTHH:MM', so comparing the text compares the times.
    if (reach <= leave) return 'Reach by must be later than Leave after. For an overnight journey, choose the next day’s date';
    if (reach > `${addDays(leave.slice(0, 10), JOURNEY_MAX_DAYS)}T${leave.slice(11)}`) {
      return `Reach by is more than ${JOURNEY_MAX_DAYS} days after Leave after. Check the dates`;
    }
  } else if (reachSet && legDay) {
    const last = addDays(legDay, JOURNEY_MAX_DAYS);
    if (reach.slice(0, 10) < legDay || reach.slice(0, 10) > last) {
      return `Reach by should be between ${formatWeekdayDate(legDay)} (the travel date) and ${formatWeekdayDate(last)}`;
    }
  }
  return '';
}

/**
 * A train or bus pick carried along when its leg's date moves from `fromDay` to `toDay`: Leave
 * after and Reach by move by the same number of days, their times stay. Anything else is returned
 * as it is.
 */
export function shiftJourney(pick, fromDay, toDay) {
  const from = (fromDay || '').slice(0, 10);
  const to = (toDay || '').slice(0, 10);
  if (!pick || !from || !to || from === to) return pick;
  const utc = (iso) => Date.UTC(...iso.split('-').map((n, i) => Number(n) - (i === 1 ? 1 : 0)));
  const days = Math.round((utc(to) - utc(from)) / 86400000);
  const move = (value) => (isJourneyTime(value) ? `${addDays(value.slice(0, 10), days)}${value.slice(10)}` : value);
  if (!isJourneyTime(pick.leave_after) && !isJourneyTime(pick.reach_by)) return pick;
  return { ...pick, leave_after: move(pick.leave_after), reach_by: move(pick.reach_by) };
}

const timesDone = (pick, seg) => olderTimes(pick) || !journeyProblem(pick, seg?.date);
/** Whether a leg's choice is complete. `seg` (the leg) is needed for train and bus legs: their
 * Leave after is checked against its date. */
export const pickDone = (pick, seg) =>
  Boolean(
    pick &&
      ((pick.choice === 'option' && pickedOptions(pick).length) ||
        (pick.choice === 'own' && (pick.note || '').trim().length >= 5) ||
        (pick.choice === 'times' && timesDone(pick, seg)) ||
        (pick.choice === 'bus' && timesDone(pick, seg) && pick.bus_types?.length)),
  );

const inr = (n) => `₹${Number(n).toLocaleString('en-IN')}`;
const dayLabel = (iso) => formatWeekdayDate(iso) || iso;
const minutes = (clock) => {
  const m = /^(\d{1,2})[:.](\d{2})/.exec(clock || '');
  return m ? Number(m[1]) * 60 + Number(m[2]) : 0;
};

/** One search per chosen window; returns [{ code, status, options, ... }] in the day's order.
 * While `paused` (a city is still being typed) nothing new is searched: a half-typed name would be
 * looked up as a place of its own. */
function useSearches(seg, windows, paused, search) {
  const [, bump] = useState(0);
  const ready = segmentComplete(seg);
  const wanted = windows.join(',');
  useEffect(() => {
    const missing = wanted ? wanted.split(',').filter((w) => !results.has(`${seg.key}|${w}`)) : [];
    if (!ready || paused || !missing.length) return undefined;
    // Wait for typing / clicking to settle before searching.
    const timer = setTimeout(() => {
      missing.forEach((w) => {
        const key = `${seg.key}|${w}`;
        if (results.has(key)) return;
        results.set(key, { status: 'loading' });
        search({ mode: seg.mode, from_city: seg.from.trim(), to_city: seg.to.trim(), travel_date: seg.date, time_windows: [w] })
          .then(({ data }) => results.set(key, { status: 'done', ...data }))
          .catch((err) => {
            const d = err.response?.data?.detail;
            results.set(key, {
              status: 'failed',
              // 422: this route can't be searched (e.g. both places nearest the same airport) — another time won't help.
              final: err.response?.status === 422,
              message: typeof d === 'string' ? d : 'Couldn’t search right now — describe what you want instead',
            });
          })
          .finally(() => bump((n) => n + 1));
      });
      bump((n) => n + 1);
    }, 700);
    return () => clearTimeout(timer);
  }, [ready, paused, wanted, seg.key, seg.mode, seg.from, seg.to, seg.date, search]);
  return ready
    ? windows.map((code) => ({ code, ...(results.get(`${seg.key}|${code}`) || { status: paused ? 'waiting' : 'loading' }) }))
    : [];
}

const sentence = (text) => (/[.!?]$/.test(text.trim()) ? text.trim() : `${text.trim()}.`);

/** "Bhubaneswar (BBI), ~112 km" for each airport / station a search used instead of a place it doesn't know. */
const nearbyText = (mode, stations) =>
  stations
    .map((s) => {
      const name = mode === 'FLIGHT' ? s.city || s.name : s.name || s.city;
      return `${name ? `${name} (${s.code})` : s.code}${s.distance_km != null ? `, ~${s.distance_km} km` : ''}`;
    })
    .join(' · ');

/** What a search did about a place it doesn't know: { lines, unreachable } from the first finished search. */
function nearbyNotes(mode, searches) {
  const nearby = searches.find((s) => s.status === 'done' && s.nearby && Object.keys(s.nearby).length)?.nearby;
  if (!nearby) return { lines: [], unreachable: null };
  const what = mode === 'FLIGHT' ? 'airport' : 'station';
  const lines = [];
  let unreachable = null;
  for (const side of ['from', 'to']) {
    const n = nearby[side];
    if (!n) continue;
    if (!n.stations?.length) {
      unreachable = `There’s no ${mode === 'FLIGHT' ? 'airport with regular flights' : 'railway station with regular trains'} within ${n.within_km} km of ${n.place}.`;
      continue;
    }
    const plural = n.stations.length > 1 ? 's' : '';
    lines.push(`${side === 'from' ? 'Leaving from' : 'Arriving at'} the nearest ${what}${plural} to ${n.place}: ${nearbyText(mode, n.stations)}`);
  }
  return { lines, unreachable };
}

function TimeChips({ seg, windows, onToggle }) {
  return (
    <div className="space-y-1.5 border-b border-slate-100 px-3 py-2.5">
      <p className="text-xs font-bold text-slate-700">
        When do you want to leave? <span className="font-medium text-slate-500">Choose one or more</span>
      </p>
      <div className="grid grid-cols-2 gap-1.5 sm:grid-cols-4" role="group" aria-label={`Departure time, ${seg.from} to ${seg.to}`}>
        {TIME_WINDOWS.map((w) => {
          const on = windows.includes(w.code);
          return (
            <button
              key={w.code}
              type="button"
              aria-pressed={on}
              onClick={() => onToggle(w.code)}
              className={`rounded-[10px] border px-1.5 py-1.5 text-center transition-colors ${
                on ? 'border-brand bg-brand/10 shadow-[inset_0_0_0_1px_theme(colors.brand)]' : 'border-slate-200 bg-white hover:bg-slate-50'
              }`}
            >
              <b className={`block text-[12.5px] ${on ? 'text-brand' : 'text-ink'}`}>{w.label}</b>
              <span className="text-[10.5px] text-slate-500">{w.name}</span>
            </button>
          );
        })}
      </div>
    </div>
  );
}

/** A train or bus leg's Leave after and Reach by, each a date and a time. The dates start on the
 * leg's travel date; an overnight journey moves Reach by to the next day. */
function JourneyTimes({ seg, pick, onChange, showErrors }) {
  const day = (seg.date || '').slice(0, 10);
  const [leaveDate, leaveTime] = splitTime(pick?.leave_after, day);
  const [reachDate, reachTime] = splitTime(pick?.reach_by, day);
  const older = olderTimes(pick);
  const problem = older ? '' : journeyProblem(pick, day);
  // Shown once a time is in (or on Submit), not before they've started.
  const started = hasTime(pick?.leave_after) || hasTime(pick?.reach_by);
  // Reach by is checked against Leave after when that's set, else against the travel date.
  const reachFrom = isJourneyTime(pick?.leave_after) ? leaveDate : day;
  const what = seg.mode === 'BUS' ? 'bus' : 'train';
  const rows = [
    {
      field: 'leave_after',
      label: 'Leave after',
      hint: 'The earliest you can set off',
      date: leaveDate,
      time: leaveTime,
      min: day,
      max: day ? addDays(day, 1) : undefined,
    },
    {
      field: 'reach_by',
      label: 'Reach by',
      hint: 'The latest you can arrive',
      date: reachDate,
      time: reachTime,
      min: reachFrom,
      max: reachFrom ? addDays(reachFrom, JOURNEY_MAX_DAYS) : undefined,
    },
  ];
  return (
    <div className="space-y-2 border-b border-slate-100 px-3 py-2.5">
      <p className="text-xs font-bold text-slate-700">
        When can you travel? <span className="font-medium text-slate-500">Fill in one or both · the travel desk books a {what} that fits</span>
      </p>
      {older ? (
        <p className="rounded-lg bg-slate-50 px-2.5 py-1.5 text-[11.5px] text-slate-600">
          Chosen earlier: leave {leaveWindowsText(pick.time_windows)}. Set the dates and times below to change it.
        </p>
      ) : null}
      <div className="grid gap-2.5 sm:grid-cols-2">
        {rows.map((r) => (
          <div key={r.field} role="group" aria-label={`${r.label}, ${seg.from} to ${seg.to}`}>
            <div className="mb-1 flex items-baseline justify-between gap-2">
              <label className="text-[11.5px] font-bold text-slate-600" htmlFor={`${seg.key}-${r.field}`}>
                {r.label}
              </label>
              {r.time ? (
                <button
                  type="button"
                  className="text-[11px] font-semibold text-slate-500 hover:text-brand hover:underline"
                  aria-label={`Clear ${r.label}`}
                  onClick={() => onChange({ [r.field]: null })}
                >
                  Clear
                </button>
              ) : null}
            </div>
            <div className="grid grid-cols-[minmax(0,1fr)_minmax(0,7.25rem)] gap-1.5">
              <DateInput
                id={`${seg.key}-${r.field}`}
                aria-label={`${r.label} date`}
                value={r.date}
                min={r.min || undefined}
                max={r.max}
                className={FIELD}
                onChange={(e) => onChange({ [r.field]: `${e.target.value}T${r.time}` })}
              />
              <input
                type="time"
                aria-label={`${r.label} time`}
                value={r.time}
                className={`${FIELD} tabular-nums`}
                onChange={(e) => onChange({ [r.field]: `${r.date}T${e.target.value}` })}
              />
            </div>
            <p className="mt-0.5 text-[10.5px] text-slate-500">{r.hint}</p>
          </div>
        ))}
      </div>
      {problem && (started || showErrors) ? (
        <p className="text-[11.5px] font-semibold text-rose-600">{problem}.</p>
      ) : (
        <p className="text-[11px] text-slate-500">Overnight journey? Set Reach by to the next day’s date.</p>
      )}
    </div>
  );
}

/** A train or bus leg: not searched — they say when they can leave and/or when they must arrive
 * (and, for a bus, what kind of bus), and whoever books finds one. */
function TimesCard({ seg, index, count, pick, onPick, showErrors }) {
  const isBus = seg.mode === 'BUS';
  const types = pick?.bus_types || [];
  const done = pickDone(pick, seg);
  const timesOk = timesDone(pick, seg);
  const title = count > 1 ? `Leg ${index + 1} · ${seg.from} → ${seg.to}` : `${seg.from} → ${seg.to}`;
  const flip = (list, code, all) => all.filter((c) => (c === code ? !list.includes(c) : list.includes(c)));
  // Keeps what's already chosen. An older pick's time windows go on any change: the server checks
  // a changed pick as a new one, which needs Leave after and Reach by.
  const save = (next) =>
    onPick({
      ...(isBus ? { choice: 'bus', bus_types: types } : { choice: 'times' }),
      option: null,
      note: null,
      time_windows: [],
      leave_after: pick?.leave_after ?? null,
      reach_by: pick?.reach_by ?? null,
      ...next,
    });

  if (!segmentComplete(seg)) {
    return (
      <div className="rounded-xl border border-dashed border-slate-200 px-3 py-2.5 text-xs text-slate-500">
        {count > 1 ? `Leg ${index + 1}: ` : ''}Fill in where you’re going and the date.
      </div>
    );
  }

  return (
    <div className={`overflow-hidden rounded-xl border ${done ? 'border-slate-200' : showErrors ? 'border-rose-300' : 'border-amber-300'}`}>
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 bg-slate-50 px-3 py-2">
        <span className="text-[13px] font-bold text-ink">
          {title} <span className="text-[11.5px] font-medium text-slate-500">· {dayLabel(seg.date)}</span>
        </span>
        <span className={`rounded-full px-2 py-0.5 text-[10.5px] font-extrabold ${done ? 'bg-emerald-100 text-emerald-800' : 'bg-amber-100 text-amber-800'}`}>
          {done
            ? '✓ Chosen'
            : !isBus || types.length
              ? 'Choose a time'
              : timesOk
                ? 'Choose a bus type'
                : 'Choose a time and bus type'}
        </span>
      </div>

      <JourneyTimes seg={seg} pick={pick} onChange={save} showErrors={showErrors} />

      {isBus ? (
      <div className="space-y-1.5 px-3 py-2.5">
        <p className="text-xs font-bold text-slate-700">
          What kind of bus? <span className="font-medium text-slate-500">Choose one or more</span>
        </p>
        <div className="grid grid-cols-2 gap-1.5 sm:grid-cols-5" role="group" aria-label={`Bus type, ${seg.from} to ${seg.to}`}>
          {BUS_TYPES.map((t) => {
            const on = types.includes(t.code);
            return (
              <button
                key={t.code}
                type="button"
                aria-pressed={on}
                onClick={() => save({ bus_types: flip(types, t.code, BUS_TYPES.map((b) => b.code)) })}
                // The fifth button fills its row on phones (two per row) instead of sitting alone.
                className={`rounded-[10px] border px-1.5 py-1.5 text-center transition-colors last:col-span-2 sm:last:col-span-1 ${
                  on ? 'border-brand bg-brand/10 shadow-[inset_0_0_0_1px_theme(colors.brand)]' : 'border-slate-200 bg-white hover:bg-slate-50'
                }`}
              >
                <b className={`block text-[12.5px] ${on ? 'text-brand' : 'text-ink'}`}>{t.label}</b>
                <span className="text-[10.5px] text-slate-500">{t.hint}</span>
              </button>
            );
          })}
        </div>
      </div>
      ) : null}

      <div className="border-t border-slate-100 bg-slate-50 px-3 py-1.5 text-[11.5px] text-slate-500">
        {isBus
          ? 'There’s no bus search: the travel desk finds and books the bus.'
          : 'There’s no train search: the travel desk books a train that fits these times, in a class your level allows.'}
      </div>
    </div>
  );
}

function LegCard({ seg, index, count, pick, onPick, showErrors, paused, search }) {
  const windows = pick?.time_windows || [];
  const searches = useSearches(seg, windows, paused, search);
  const done = pickDone(pick, seg);
  const loading = searches.filter((s) => s.status === 'loading');
  const waiting = searches.filter((s) => s.status === 'waiting');
  const failed = searches.filter((s) => s.status === 'failed');
  const { lines: nearbyLines, unreachable } = nearbyNotes(seg.mode, searches);
  const options = searches
    .filter((s) => s.status === 'done')
    .flatMap((s) => (s.options || []).map((o) => ({ ...o, searched_at: s.searched_at })))
    .sort((a, b) => minutes(a.depart_time) - minutes(b.depart_time))
    // Two windows' searches can both return the same train/flight (with different times): keep the first.
    .filter((o, i, all) => {
      const number = (o.number || '').replace(/\s/g, '').toUpperCase();
      return !number || all.findIndex((x) => (x.number || '').replace(/\s/g, '').toUpperCase() === number) === i;
    });
  const nothing = windows.length > 0 && !loading.length && !waiting.length && !options.length;
  const own = pick?.choice === 'own' || nothing;
  const title = count > 1 ? `Leg ${index + 1} · ${seg.from} → ${seg.to}` : `${seg.from} → ${seg.to}`;
  const windowText = leaveWindowsText(loading.map((s) => s.code)) || leaveWindowsText(windows);

  const toggle = (code) => {
    const next = TIME_WINDOWS.map((w) => w.code).filter((c) => (c === code ? !windows.includes(c) : windows.includes(c)));
    if (!next.includes(code)) {
      // Let a failed search be tried again if they choose this time later.
      const key = `${seg.key}|${code}`;
      if (results.get(key)?.status === 'failed') results.delete(key);
    }
    // A picked flight leaving in a time they've just removed is no longer one of their choices.
    if (pick?.choice === 'option') {
      const kept = chosen.filter((o) => !o.time_window || next.includes(o.time_window));
      onPick(kept.length ? { ...pick, options: kept, option: kept[0], time_windows: next } : { time_windows: next });
      return;
    }
    onPick({ ...pick, time_windows: next });
  };
  const choose = (choice) => onPick({ ...(choice || {}), time_windows: windows });
  // Their flights, best first: picking one adds it as the next choice (up to MAX_FLIGHTS), picking
  // it again takes it off; "move up" re-ranks.
  const chosen = pick?.choice === 'option' ? pickedOptions(pick) : [];
  const setChosen = (list, searchedAt) =>
    choose(
      list.length
        ? { choice: 'option', options: list, option: list[0], note: null, searched_at: pick?.searched_at || searchedAt || null }
        : null,
    );
  const toggleOption = (option, searchedAt) => {
    const at = chosen.findIndex((c) => sameOption(c, option));
    if (at >= 0) setChosen(chosen.filter((_, i) => i !== at));
    else if (chosen.length < MAX_FLIGHTS) setChosen([...chosen, option], searchedAt);
  };
  const moveUp = (i) => setChosen([...chosen.slice(0, i - 1), chosen[i], chosen[i - 1], ...chosen.slice(i + 1)]);
  const full = chosen.length >= MAX_FLIGHTS;

  if (!segmentComplete(seg)) {
    return (
      <div className="rounded-xl border border-dashed border-slate-200 px-3 py-2.5 text-xs text-slate-500">
        {count > 1 ? `Leg ${index + 1}: ` : ''}Fill in where you’re going and the date to see {MODE_PLURAL[seg.mode] || 'options'}.
      </div>
    );
  }

  return (
    <div className={`overflow-hidden rounded-xl border ${done ? 'border-slate-200' : showErrors ? 'border-rose-300' : 'border-amber-300'}`}>
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 bg-slate-50 px-3 py-2">
        <span className="text-[13px] font-bold text-ink">
          {title} <span className="text-[11.5px] font-medium text-slate-500">· {dayLabel(seg.date)}</span>
        </span>
        <span className={`rounded-full px-2 py-0.5 text-[10.5px] font-extrabold ${done ? 'bg-emerald-100 text-emerald-800' : 'bg-amber-100 text-amber-800'}`}>
          {done ? (chosen.length > 1 ? `✓ ${chosen.length} chosen` : '✓ Chosen') : windows.length ? `Pick up to ${MAX_FLIGHTS}` : 'Pick a time'}
        </span>
      </div>

      <TimeChips seg={seg} windows={windows} onToggle={toggle} />

      {!windows.length ? (
        <p className="px-3 py-3 text-xs text-slate-500">Choose a time to see {MODE_PLURAL[seg.mode] || 'options'}.</p>
      ) : null}

      {windows.length && nearbyLines.length ? (
        <div className="space-y-0.5 border-b border-slate-100 bg-sky-50/70 px-3 py-2 text-[11.5px] text-slate-600">
          {nearbyLines.map((line) => (
            <p key={line}>{line}</p>
          ))}
        </div>
      ) : null}

      {chosen.length ? (
        <div className="border-b border-slate-100 bg-brand/[0.03] px-3 py-2">
          <p className="text-[11.5px] font-bold text-slate-700">Your choices, best first · the travel agent books the first one available</p>
          <ol className="mt-1.5 space-y-1" aria-label="Your flight choices">
            {chosen.map((o, i) => {
              const name = [o.name || o.operator, o.number].filter(Boolean).join(' ');
              return (
                <li key={`${o.number}-${o.depart_time}`} className="flex items-center gap-2 text-xs text-slate-700">
                  <span className="w-8 flex-none rounded-full bg-brand px-1.5 py-px text-center text-[10.5px] font-extrabold text-white">{RANK[i]}</span>
                  <span className="min-w-0 flex-1 truncate">
                    <b className="text-ink">{name}</b>
                    {o.depart_time ? <span className="tabular-nums"> · {o.depart_time}{o.arrive_time ? ` → ${o.arrive_time}` : ''}</span> : null}
                  </span>
                  {i > 0 ? (
                    <button type="button" aria-label={`Move ${name} up`} title="Move up" onClick={() => moveUp(i)} className="grid h-6 w-6 place-items-center rounded-md text-slate-500 hover:bg-slate-100 hover:text-ink">
                      <ArrowUp size={13} />
                    </button>
                  ) : null}
                  <button type="button" aria-label={`Remove ${name}`} title="Remove" onClick={() => toggleOption(o)} className="grid h-6 w-6 place-items-center rounded-md text-slate-500 hover:bg-rose-50 hover:text-rose-700">
                    <X size={13} />
                  </button>
                </li>
              );
            })}
          </ol>
          <p className="mt-1 text-[11px] text-slate-500">
            {full ? `That’s ${MAX_FLIGHTS}: take one off to pick another.` : `You can add ${MAX_FLIGHTS - chosen.length} more as back-ups.`}
          </p>
        </div>
      ) : null}

      {options.length ? (
        <div role="group" aria-label={title}>
          {options.map((o, i) => {
            const { searched_at: searchedAt, ...option } = o;
            const rank = chosen.findIndex((c) => sameOption(c, option));
            const checked = rank >= 0;
            const blocked = !checked && full;
            return (
              <button
                key={`${o.number}-${o.depart_time}-${i}`}
                type="button"
                role="checkbox"
                aria-checked={checked}
                aria-disabled={blocked}
                title={blocked ? `You’ve picked ${MAX_FLIGHTS}: take one off first` : undefined}
                onClick={() => !blocked && toggleOption(option, searchedAt)}
                className={`grid w-full grid-cols-[26px_minmax(0,1fr)_auto] items-center gap-2.5 border-t border-slate-100 px-3 py-2 text-left first:border-t-0 ${
                  checked ? 'bg-brand/10 shadow-[inset_3px_0_0_theme(colors.brand)]' : blocked ? 'cursor-not-allowed bg-white opacity-50' : 'bg-white hover:bg-slate-50'
                }`}
              >
                {checked ? (
                  <span className="rounded-full bg-brand py-px text-center text-[10px] font-extrabold text-white">{RANK[rank]}</span>
                ) : (
                  <span className="mx-auto h-[18px] w-[18px] rounded-md border-2 border-slate-300" />
                )}
                <span className="min-w-0">
                  <span className="flex flex-wrap items-baseline gap-x-2">
                    <b className="text-[13px] text-ink">{o.name || o.operator}</b>
                    {o.number ? <span className="font-mono text-[11.5px] text-slate-500">{o.number}</span> : null}
                    {o.operator && o.operator !== o.name && seg.mode !== 'TRAIN' ? <span className="text-[11.5px] text-slate-500">{o.operator}</span> : null}
                  </span>
                  <span className="mt-0.5 flex flex-wrap items-center gap-x-1.5 gap-y-0.5 text-xs text-slate-600">
                    <span className="font-bold tabular-nums text-ink">
                      {o.depart_time}
                      {o.from_station ? ` ${o.from_station}` : ''} → {o.arrive_time}
                      {o.to_station ? ` ${o.to_station}` : ''}
                    </span>
                    {o.duration ? <span>· {o.duration}</span> : null}
                    {o.travel_class ? <span className="rounded-full bg-slate-100 px-1.5 py-px text-[10.5px] font-bold text-slate-600">{o.travel_class}</span> : null}
                  </span>
                </span>
                {/* Trains are shown without prices; timetable and schedule results have none. */}
                {o.fare_inr || (seg.mode !== 'TRAIN' && o.source !== 'schedule') ? (
                  <span className="text-right text-xs">
                    {o.fare_inr ? <b className="block text-[13.5px] tabular-nums text-ink">~{inr(o.fare_inr)}</b> : null}
                    <span className="text-[10.5px] text-slate-400">{o.fare_inr ? 'approx. fare' : 'fare not shown'}</span>
                  </span>
                ) : (
                  <span />
                )}
              </button>
            );
          })}
        </div>
      ) : null}

      {loading.length ? (
        <p className="flex items-center gap-2 border-t border-slate-100 px-3 py-3 text-xs text-slate-500 first:border-t-0">
          <Clock size={14} className="animate-spin" /> Looking for {MODE_PLURAL[seg.mode]} leaving {windowText} on {dayLabel(seg.date)}…
        </p>
      ) : null}

      {waiting.length && !loading.length ? (
        <p className="border-t border-slate-100 px-3 py-3 text-xs text-slate-500 first:border-t-0">
          Finish typing where you’re going to see {MODE_PLURAL[seg.mode]}.
        </p>
      ) : null}

      {failed.length && !nothing ? (
        <p className="border-t border-slate-100 px-3 py-2 text-xs text-slate-500">Couldn’t search {leaveWindowsText(failed.map((s) => s.code))} right now.</p>
      ) : null}

      {nothing ? (
        <p className="border-t border-slate-100 px-3 py-2 text-xs text-slate-500">
          {unreachable
            ? `${unreachable} Tell the travel desk what you’d like.`
            : failed.length === windows.length
              ? `${sentence(failed[0].message)} ${failed.every((s) => s.final) ? 'Tell the travel desk what you’d like.' : 'Choose another time, or tell the travel desk what you’d like.'}`
              : `No ${MODE_PLURAL[seg.mode]} found leaving ${leaveWindowsText(windows)} on this day. Choose another time, or tell the travel desk what you’d like.`}
        </p>
      ) : null}

      {own ? (
        <div className="border-t border-slate-100 px-3 py-2.5">
          <label className="mb-1 block text-xs font-bold text-slate-700" htmlFor={`own-${seg.key}`}>
            Tell the travel desk what you’d like
          </label>
          <textarea
            id={`own-${seg.key}`}
            rows={2}
            className="w-full rounded-[10px] border border-slate-200 px-2.5 py-2 text-[13px] text-ink outline-none focus:border-brand"
            placeholder={`e.g. any evening ${seg.mode === 'FLIGHT' ? 'flight' : seg.mode === 'BUS' ? 'bus' : 'train'} after 6 pm`}
            value={pick?.choice === 'own' ? pick.note || '' : ''}
            onChange={(e) => choose({ choice: 'own', option: null, note: e.target.value })}
          />
        </div>
      ) : null}

      {options.length ? (
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 bg-slate-50 px-3 py-1.5 text-[11.5px] text-slate-500">
          <span>
            {options.every((o) => o.source === 'timetable')
              ? 'From the Indian Railways timetable · seats and fares are checked by the travel desk'
              : options.every((o) => o.source === 'schedule')
                ? 'From airline schedules · seats and fares are checked by the travel desk'
                : 'Found with Google by Gemini and checked against timetables · fares are estimates; the travel desk confirms'}
          </span>
          <button
            type="button"
            className="font-bold text-brand hover:underline"
            onClick={() => choose(pick?.choice === 'own' ? null : { choice: 'own', option: null, note: '' })}
          >
            {pick?.choice === 'own' ? 'Pick from the list instead' : 'None of these — describe what you want'}
          </button>
        </div>
      ) : null}
    </div>
  );
}

export default function LegPicker({ segments, picks, onChange, showErrors, paused = false, search = defaultSearch }) {
  const modes = new Set(segments.map((s) => s.mode));
  const allBus = modes.size === 1 && modes.has('BUS');
  const allTrain = modes.size === 1 && modes.has('TRAIN');
  // Only flights are searched; train and bus legs just say when (and what kind of bus).
  const anySearch = modes.has('FLIGHT');
  const what = modes.size === 1 ? MODE_PLURAL[[...modes][0]] || 'options' : 'how you’ll travel';
  const left = segments.filter((s) => segmentComplete(s) && !pickDone(picks[s.key], s)).length;
  return (
    <section className="space-y-2" aria-label="Choose your options">
      <p className={EYEBROW}>
        {allBus ? 'Your bus' : allTrain ? 'Your train' : modes.size === 1 ? `Choose your ${what}` : 'How you’ll travel'} <span className="font-semibold normal-case tracking-normal">· required for each leg</span>
      </p>
      {segments.map((seg, i) => {
        const Card = seg.mode === 'FLIGHT' ? LegCard : TimesCard;
        return (
          <Card
            key={seg.key}
            seg={seg}
            index={seg.index ?? i}
            count={seg.count ?? segments.length}
            pick={picks[seg.key]}
            onPick={(pick) => onChange({ ...picks, [seg.key]: pick })}
            showErrors={showErrors}
            paused={paused}
            search={search}
          />
        );
      })}
      {showErrors && left ? (
        <p role="alert" className="text-xs font-semibold text-rose-600">
          {allBus
            ? `Fill in Leave after or Reach by, and a bus type, for ${left === 1 ? 'the leg' : `${left} legs`} above.`
            : !anySearch
              ? `Fill in Leave after or Reach by for ${left === 1 ? 'the leg' : `${left} legs`} above.`
              : `Complete ${left === 1 ? 'the leg' : `${left} legs`} above: choose an option, or describe what you want.`}
        </p>
      ) : null}
    </section>
  );
}
