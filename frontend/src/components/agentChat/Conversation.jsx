import { CheckCircle2, ClipboardPaste, CornerDownRight, FileText, Loader2, MessageSquare, Paperclip, Plus, Send, Sparkles, Ticket, Trash2, X } from 'lucide-react';
import { Fragment, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';

import { formatDate, formatTime, formatWeekdayDate } from '../../utils/formatters';
import useBodyScrollLock from '../../hooks/useBodyScrollLock';
import DateInput from '../ui/DateInput';
import { fareText } from './fareText';
import { optionsFromClipboard, optionsFromRows, rowsFromHtml } from '../../utils/parseOptionsTable';
import {
  PERIODS,
  collapsedRows,
  durationBetween,
  latestChoiceIds,
  latestOfferIds,
  optionRowProblems,
  orderedOptions,
  periodCounts,
  periodOf,
  problemFromServer,
} from './chatHelpers';

/**
 * The booking conversation between the admins and one travel agent (backend:
 * agent_conversation_service). Shared by the agent's booking page (/book/:token) and the admin's
 * private page (/agent-messages/:token) — neither signs in, so both talk to the public API with a
 * plain axios instance, never services/api.js.
 *
 * Ticket options follow the table agents already send by email: Flight No | From | Departure | To |
 * Arrival | Fare Type | Duration | Class | Fare, under a heading like "Outbound: Delhi – Lucknow".
 *
 * Shown as a chat (ChatPane: the messages scroll, the box stays under them): the viewer's own
 * messages on the right, a divider per day, each list of options as a list to choose from
 * (chatHelpers: cheapest first, filtered by when it leaves, shortened), older lists for the same
 * leg folded. On the admin's page an agent's message can also be sent to the traveller ("Ask"), and
 * their reply passed on to the agent (AdminConversationPage, through `renderBelow`, `onAsk` and the
 * composer's `prefill`).
 */
export const PUBLIC_API = `${(import.meta.env.VITE_API_BASE_URL || 'http://localhost:9200/api/v1/').replace(/\/$/, '')}/public`;
export const MAX_FILES = 5;
export const MAX_OPTIONS = 25;
const MAX_BODY = 4000;
const ACCEPT = '.pdf,.jpg,.jpeg,.png,.heic';
const RANK = ['1st', '2nd', '3rd'];

export function errorText(err, fallback) {
  const detail = err?.response?.data?.detail;
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail) && detail[0]?.msg) return detail[0].msg;
  return fallback;
}

/** ₹10,309.00 — rupees and paise, as agents quote fares (kept in ./fareText; exported here too). */
export { fareText };

/** "Outbound: Delhi – Lucknow" — the heading agents put over a leg's options (as the server does). */
export function legHeading(tripType, seq, from, to) {
  const direction = tripType === 'MULTI_CITY' ? `Leg ${seq}` : tripType === 'ROUND_TRIP' && seq === 2 ? 'Return' : 'Outbound';
  return `${direction}: ${from || '—'} – ${to || '—'}`;
}

/** One offered ticket in a line: name, route with times, class / fare type, fare. */
export function optionParts(o) {
  const name = [o.name, o.number].filter(Boolean).join(' ') || 'Option';
  const dep = [o.from_station, o.depart_time].filter(Boolean).join(' ');
  const arr = [o.to_station, o.arrive_time].filter(Boolean).join(' ');
  const route = dep && arr ? `${dep} → ${arr}` : dep || arr;
  return { name, details: [route, o.travel_class, o.fare_type].filter(Boolean).join(' · '), fare: fareText(o.fare_inr) };
}

export const initials = (name) =>
  (name || '?')
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((w) => w[0].toUpperCase())
    .join('');


function FileChips({ files, fileUrl }) {
  if (!files?.length) return null;
  return (
    <div className="mt-2 flex flex-wrap gap-1.5">
      {files.map((f) => (
        <a
          key={f.id}
          href={fileUrl(f.id)}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex max-w-full items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-semibold text-ink hover:bg-slate-50"
        >
          <FileText size={13} className="flex-none text-slate-400" />
          <span className="truncate">{f.filename}</span>
        </a>
      ))}
    </div>
  );
}

// A list longer than this shows its first rows (cheapest first) and "Show N more".
const SHORT_LIST = 6;
const CHIP = 'rounded-full px-2 py-px text-[11px] font-bold';

/** "Delhi (T3) → Lucknow (T3)", and the day when it isn't the leg's day. */
function stationsLine(o, legDate) {
  const stations = [o.from_station, o.to_station].filter(Boolean).join(' → ');
  const day = o.depart_date && o.depart_date !== legDate ? formatDate(o.depart_date) : '';
  return [stations, day].filter(Boolean).join(' · ');
}

/**
 * An agent's ticket options for one leg, as a list to choose from. In the agent's order (or by
 * fare, cheapest first), filtered by when it leaves, shortened to the first few with "Show N more" — the chosen
 * one, the traveller's preference and the selected one always show. Each keeps the agent's number.
 *
 * With `canChoose` (an admin, leg not booked yet) each row is a radio, and the bar under the list
 * says "Tell the agent to book this" (`onChoose(messageId, index)`), and "Ask <traveller> first"
 * when the message can still be sent to them (`onAsk(messageId)`). `folded`: an older list for a
 * leg the agent has since sent a newer one for — shown as one line until opened.
 */
function OptionsCard({ message, onChoose, canChoose, choosingKey, travellerName, folded: startFolded = false, onAsk }) {
  const options = message.options || [];
  const tags = message.option_tags || [];
  const legDate = message.leg_date || null;
  const chosen = message.chosen_index ?? null;
  const preferred = message.traveller_pref_index ?? null;
  const [folded, setFolded] = useState(startFolded);
  // The agent's order, so the numbers run 1, 2, 3 as in their table; sorting by fare is a switch.
  const [cheapest, setCheapest] = useState(false);
  const [period, setPeriod] = useState(null);
  const [showAll, setShowAll] = useState(false);
  const [picked, setPicked] = useState(chosen ?? preferred);
  // A list is at most 25 rows: worked out on each render.
  const counts = periodCounts(options);
  const lowest = orderedOptions(options)[0];

  const filterable = options.length > SHORT_LIST && PERIODS.filter((p) => counts[p.key]).length > 1;
  const rows = orderedOptions(options, cheapest).filter((r) => !period || periodOf(r.o.depart_time) === period);
  const shown = showAll || period ? rows : collapsedRows(rows, SHORT_LIST, [chosen, preferred, picked]);
  const more = rows.length - shown.length;
  const pickedOption = picked !== null ? options[picked] : null;
  const busy = Boolean(choosingKey);
  const sending = choosingKey === `${message.id}:${picked}`;
  const canAsk = Boolean(onAsk && message.can_share && !message.share);
  const header = (
    <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1 border-b border-slate-100 bg-slate-50 px-3.5 py-2 text-xs">
      <Ticket size={13} className="text-brand" />
      <b className="text-brand">
        {options.length} {options.length === 1 ? 'option' : 'options'}
      </b>
      {message.leg_heading ? <span className="font-semibold text-ink">{message.leg_heading}</span> : null}
      {legDate ? <span className="text-slate-500">{formatWeekdayDate(legDate)}</span> : null}
    </div>
  );

  if (folded) {
    const chosenOption = chosen !== null ? optionParts(options[chosen] || {}) : null;
    return (
      <div className="mt-2 overflow-hidden rounded-xl border border-slate-200 bg-white">
        {header}
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 px-3.5 py-2.5 text-[13px] text-slate-600">
          <span>
            {chosenOption ? (
              <>
                {message.chosen_by} chose <b className="text-ink">{chosenOption.name}</b>
                {chosenOption.fare ? ` · ${chosenOption.fare}` : ''}.{' '}
              </>
            ) : null}
            {message.mine ? 'You' : 'The agent'} sent a newer list for this leg below.
          </span>
          <button type="button" onClick={() => setFolded(false)} className="font-bold text-brand hover:underline">
            Show this list
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="mt-2 overflow-hidden rounded-xl border border-slate-200 bg-white">
      {header}
      {filterable || options.length > 2 ? (
        <div className="flex flex-wrap items-center gap-1.5 border-b border-slate-100 px-3.5 py-2">
          {filterable
            ? [{ key: null, label: `All ${options.length}` }, ...PERIODS.filter((p) => counts[p.key]).map((p) => ({ key: p.key, label: `${p.label} · ${counts[p.key]}` }))].map(
                (f) => (
                  <button
                    key={f.key || 'all'}
                    type="button"
                    aria-pressed={period === f.key}
                    onClick={() => setPeriod(f.key)}
                    className={`rounded-full border px-3 py-1 text-xs font-bold transition-colors ${
                      period === f.key ? 'border-brand bg-brand text-white' : 'border-slate-200 bg-white text-slate-700 hover:border-slate-300'
                    }`}
                  >
                    {f.label}
                  </button>
                ),
              )
            : null}
          <span className="flex-1" />
          {cheapest ? <span className="text-xs text-slate-500">Sorted by fare — the numbers are the agent’s</span> : null}
          <button
            type="button"
            aria-pressed={cheapest}
            onClick={() => setCheapest(!cheapest)}
            className="rounded-md px-1.5 py-1 text-xs font-bold text-brand hover:bg-brand/5"
          >
            {cheapest ? 'Back to the agent’s order' : 'Sort by fare'}
          </button>
        </div>
      ) : null}
      <div>
        <ul className="divide-y divide-slate-100">
          {shown.map(({ o, index }) => {
            const tag = tags[index] || {};
            const isChosen = chosen === index;
            const isPicked = canChoose && picked === index;
            const nextDay = Boolean(o.depart_date && o.arrive_date && o.arrive_date > o.depart_date);
            const name = [o.name, o.number].filter(Boolean).join(' ') || 'Option';
            const where = stationsLine(o, legDate);
            const cells = (
              <>
                <span className="min-w-0">
                  <span className="flex items-baseline gap-1.5">
                    <span className="text-[11px] font-bold tabular-nums text-slate-400">{index + 1}.</span>
                    <span className="break-words text-sm font-bold text-ink">{name}</span>
                  </span>
                  <span className="mt-0.5 flex flex-wrap items-center gap-1">
                    {o.travel_class || o.fare_type ? <span className="mr-1 text-xs text-slate-500">{[o.travel_class, o.fare_type].filter(Boolean).join(' · ')}</span> : null}
                    {isChosen ? (
                      <span className={`${CHIP} inline-flex items-center gap-1 bg-emerald-600 text-white`}>
                        <CheckCircle2 size={11} /> Chosen by {message.chosen_by}
                      </span>
                    ) : null}
                    {preferred === index ? <span className={`${CHIP} bg-sky-100 text-sky-800`}>{travellerName || 'Traveller'} prefers this</span> : null}
                    {tag.traveller_rank ? <span className={`${CHIP} bg-brand/10 text-brand`}>Traveller’s {RANK[tag.traveller_rank - 1]} choice</span> : null}
                    {tag.lowest || (!tags.length && lowest?.index === index && options.length > 1) ? (
                      <span className={`${CHIP} bg-emerald-100 text-emerald-800`}>Lowest fare</span>
                    ) : null}
                  </span>
                  {o.note ? <span className="mt-0.5 block text-xs italic text-slate-500">{o.note}</span> : null}
                  {/* On a phone the times go under the name, so the fare stays in view. */}
                  <span className="mt-0.5 block text-xs font-semibold tabular-nums text-slate-700 sm:hidden">
                    {o.depart_time || '—'} → {o.arrive_time || '—'}
                    {nextDay ? ' (+1)' : ''}
                    {o.duration ? ` · ${o.duration}` : ''}
                  </span>
                </span>
                <span className="hidden min-w-0 sm:block">
                  <span className="block text-sm font-bold tabular-nums text-ink">
                    {o.depart_time || '—'} → {o.arrive_time || '—'}
                    {nextDay ? <span className="ml-0.5 align-top text-[10px] font-bold text-amber-700">+1</span> : null}
                  </span>
                  {where ? <span className="block break-words text-xs text-slate-500">{where}</span> : null}
                </span>
                <span className="hidden text-xs tabular-nums text-slate-500 sm:block">{o.duration || '—'}</span>
                <span className="text-right text-sm font-extrabold tabular-nums text-ink">{fareText(o.fare_inr) || '—'}</span>
              </>
            );
            const grid = 'grid items-center gap-3 px-3.5 py-2.5';
            return (
              <li key={index} className={isChosen ? 'bg-emerald-50/70' : isPicked ? 'bg-brand/[0.05] shadow-[inset_3px_0_0_#116149]' : ''}>
                {canChoose ? (
                  <label className={`${grid} cursor-pointer grid-cols-[18px_minmax(0,1fr)_auto] hover:bg-slate-50/70 sm:grid-cols-[18px_minmax(0,1.6fr)_minmax(0,1.3fr)_52px_92px]`}>
                    <input
                      type="radio"
                      name={`offer-${message.id}`}
                      checked={picked === index}
                      onChange={() => setPicked(index)}
                      className="h-4 w-4 accent-[#116149]"
                    />
                    {cells}
                  </label>
                ) : (
                  <div className={`${grid} grid-cols-[minmax(0,1fr)_auto] sm:grid-cols-[minmax(0,1.6fr)_minmax(0,1.3fr)_52px_92px]`}>{cells}</div>
                )}
              </li>
            );
          })}
          {!rows.length ? <li className="px-3.5 py-4 text-center text-xs text-slate-500">None leave then.</li> : null}
        </ul>
      </div>
      {more > 0 ? (
        <button type="button" onClick={() => setShowAll(true)} className="w-full border-t border-slate-100 py-2.5 text-xs font-bold text-brand hover:bg-slate-50">
          Show {more} more
        </button>
      ) : showAll && rows.length > SHORT_LIST && !period ? (
        <button type="button" onClick={() => setShowAll(false)} className="w-full border-t border-slate-100 py-2.5 text-xs font-bold text-slate-500 hover:bg-slate-50">
          Show fewer
        </button>
      ) : null}
      {canChoose ? (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2 bg-ink px-3.5 py-3 text-white">
          <span className="min-w-0 flex-1">
            {pickedOption ? (
              <>
                <span className="block text-[11px] text-slate-300">{picked === chosen ? 'Chosen — the agent is booking this' : `Selected: option ${picked + 1}`}</span>
                <span className="block break-words text-sm font-bold">
                  {[optionParts(pickedOption).name, [pickedOption.depart_time, pickedOption.arrive_time].filter(Boolean).join(' → '), fareText(pickedOption.fare_inr)]
                    .filter(Boolean)
                    .join(' · ')}
                </span>
              </>
            ) : (
              <span className="text-sm text-slate-300">Pick the ticket the agent should book.</span>
            )}
          </span>
          {canAsk ? (
            <button
              type="button"
              onClick={() => onAsk(message.id)}
              className="h-10 rounded-lg border border-slate-500 px-3.5 text-[13px] font-bold text-white hover:bg-white/10"
            >
              Ask {travellerName || 'the traveller'} first
            </button>
          ) : null}
          <button
            type="button"
            onClick={() => onChoose(message.id, picked)}
            disabled={picked === null || picked === chosen || busy}
            className="h-10 rounded-lg bg-[#2fbf86] px-4 text-[13px] font-extrabold text-[#0b2e22] hover:bg-[#3fd096] disabled:cursor-not-allowed disabled:opacity-40"
          >
            {sending ? 'Sending…' : chosen !== null && picked !== chosen ? 'Book this one instead' : 'Tell the agent to book this'}
          </button>
        </div>
      ) : null}
    </div>
  );
}

/**
 * An admin's choice from a list of options, as a small ticket in the middle of the chat: who chose
 * which option for which leg, then the ticket — flight, times, stations, class and the fare.
 * `replaced`: a later choice for the same leg took its place (the agent books the latest), so it's
 * greyed out.
 */
function ChoiceCard({ message, option, who, replaced }) {
  const name = [option.name, option.number].filter(Boolean).join(' ') || 'Option';
  const nextDay = Boolean(option.depart_date && option.arrive_date && option.arrive_date > option.depart_date);
  const stations = [option.from_station, option.to_station].filter(Boolean).join(' → ');
  const kind = [option.travel_class, option.fare_type].filter(Boolean).join(' · ');
  return (
    <div
      className={`mx-auto w-full max-w-[580px] overflow-hidden rounded-2xl border bg-white ${
        replaced ? 'border-slate-200 opacity-70' : 'border-emerald-200 shadow-sm'
      }`}
    >
      <div className={`flex flex-wrap items-center gap-x-2 gap-y-0.5 px-4 py-2 text-xs ${replaced ? 'bg-slate-50 text-slate-600' : 'bg-emerald-50 text-emerald-900'}`}>
        <CheckCircle2 size={14} className={replaced ? 'text-slate-400' : 'text-emerald-600'} />
        <span>
          <b>{who}</b> chose option {message.option_index + 1}
        </span>
        <span className="flex-1" />
        {replaced ? <span className="rounded-full bg-slate-200 px-2 py-px text-[11px] font-bold text-slate-600">Replaced</span> : null}
        <time className="tabular-nums opacity-80">{formatTime(message.created_at)}</time>
      </div>
      {message.leg_label ? (
        <p className="px-4 pt-2.5 text-[11px] font-bold uppercase tracking-wide text-slate-500">
          {message.leg_label}
          {replaced ? <span className="ml-1.5 font-semibold normal-case tracking-normal">· a later choice took its place</span> : null}
        </p>
      ) : null}
      <div
        className={`grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-1 px-4 pb-3 sm:grid-cols-[minmax(0,1fr)_minmax(0,1.2fr)_auto] ${message.leg_label ? 'pt-1.5' : 'pt-3'}`}
      >
        <div className="min-w-0">
          <p className="text-sm font-bold text-ink">{name}</p>
          {kind ? <p className="text-xs text-slate-500">{kind}</p> : null}
        </div>
        <div className="col-span-2 row-start-2 min-w-0 sm:col-span-1 sm:row-start-auto">
          <p className="text-sm font-bold tabular-nums text-ink">
            {option.depart_time || '—'} → {option.arrive_time || '—'}
            {nextDay ? <span className="ml-0.5 align-top text-[10px] font-bold text-amber-700">+1</span> : null}
          </p>
          {stations ? <p className="text-xs text-slate-500">{stations}</p> : null}
        </div>
        <p className={`text-right text-base font-extrabold tabular-nums ${replaced ? 'text-slate-500 line-through' : 'text-ink'}`}>{fareText(option.fare_inr) || '—'}</p>
      </div>
    </div>
  );
}

/**
 * The option the traveller said they'd prefer, on their reply passed on to the agent
 * (`message.traveller_option`: {index, option, heading, mode, traveller}): one row laid out as in
 * the agent's list — their number, name, class / fare type, times and stations, duration and fare.
 */
function PreferredTicket({ preferred }) {
  const o = preferred.option || {};
  const name = [o.name, o.number].filter(Boolean).join(' ') || 'Option';
  const nextDay = Boolean(o.depart_date && o.arrive_date && o.arrive_date > o.depart_date);
  const stations = [o.from_station, o.to_station].filter(Boolean).join(' → ');
  const kind = [o.travel_class, o.fare_type].filter(Boolean).join(' · ');
  return (
    <div className="mt-2 overflow-hidden rounded-xl border border-slate-200 bg-white text-left">
      <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1 border-b border-slate-100 bg-sky-50 px-3.5 py-2 text-xs">
        <Ticket size={13} className="text-sky-700" />
        <b className="text-sky-900">
          {preferred.traveller || 'The traveller'} would prefer option {preferred.index + 1}
        </b>
        {preferred.heading ? <span className="font-semibold text-ink">{preferred.heading}</span> : null}
      </div>
      <div className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-3 px-3.5 py-2.5 sm:grid-cols-[minmax(0,1.6fr)_minmax(0,1.3fr)_52px_92px]">
        <span className="min-w-0">
          <span className="flex items-baseline gap-1.5">
            <span className="text-[11px] font-bold tabular-nums text-slate-400">{preferred.index + 1}.</span>
            <span className="break-words text-sm font-bold text-ink">{name}</span>
          </span>
          {kind ? <span className="mt-0.5 block text-xs text-slate-500">{kind}</span> : null}
          <span className="mt-0.5 block text-xs font-semibold tabular-nums text-slate-700 sm:hidden">
            {o.depart_time || '—'} → {o.arrive_time || '—'}
            {nextDay ? ' (+1)' : ''}
            {o.duration ? ` · ${o.duration}` : ''}
          </span>
        </span>
        <span className="hidden min-w-0 sm:block">
          <span className="block text-sm font-bold tabular-nums text-ink">
            {o.depart_time || '—'} → {o.arrive_time || '—'}
            {nextDay ? <span className="ml-0.5 align-top text-[10px] font-bold text-amber-700">+1</span> : null}
          </span>
          {stations ? <span className="block break-words text-xs text-slate-500">{stations}</span> : null}
        </span>
        <span className="hidden text-xs tabular-nums text-slate-500 sm:block">{o.duration || '—'}</span>
        <span className="text-right text-sm font-extrabold tabular-nums text-ink">{fareText(o.fare_inr) || '—'}</span>
      </div>
    </div>
  );
}

/**
 * The messages, oldest first, as a chat: the viewer's own on the right, the other side's on the
 * left, a divider for each day. An admin's choice is one line in the middle. `onChoose(messageId,
 * index)`: the admin's choice on a list of options (only when `canChoose` and that leg isn't
 * booked yet — `bookedLegs`, a Set of leg numbers); `onAsk(messageId)`: "Ask <traveller> first".
 * `renderBelow(message)`: anything under a message (the admin's "Ask" and the traveller's reply);
 * `travellerName` labels the option the traveller said they'd prefer.
 */
export function MessageThread({
  messages,
  fileUrl,
  onChoose,
  canChoose = false,
  bookedLegs,
  choosingKey,
  emptyText,
  renderBelow,
  travellerName,
  onAsk,
}) {
  const latest = useMemo(() => latestOfferIds(messages), [messages]);
  const standing = useMemo(() => latestChoiceIds(messages), [messages]);
  if (!messages.length) {
    return (
      <div className="flex h-full min-h-[200px] flex-col items-center justify-center gap-2 px-6 text-center">
        <span className="grid h-11 w-11 place-items-center rounded-full bg-white text-slate-400 shadow-sm">
          <MessageSquare size={18} />
        </span>
        <p className="max-w-sm text-sm text-slate-500">{emptyText}</p>
      </div>
    );
  }
  let lastDay = null;
  return (
    <ol className="space-y-4">
      {messages.map((m) => {
        const day = formatDate(m.created_at);
        const newDay = day !== lastDay;
        lastDay = day;
        const agent = m.sender === 'AGENT';
        const who = m.mine ? 'You' : m.sender_name;
        const offer = m.kind === 'OPTIONS';
        const picked = m.kind === 'CHOICE' && m.chosen_option ? m.chosen_option : null;
        const hasBubble = Boolean(m.body || offer || m.files?.length || m.from_traveller);
        const below = renderBelow ? renderBelow(m) : null;
        return (
          <Fragment key={m.id}>
            {newDay ? (
              <li className="flex justify-center" aria-hidden="true">
                <span className="rounded-full bg-slate-200/80 px-3 py-0.5 text-xs font-semibold text-slate-600">{formatWeekdayDate(m.created_at)}</span>
              </li>
            ) : null}
            <li className={`flex flex-col gap-1 ${m.mine && !picked ? 'items-end' : 'items-start'}`}>
              {picked ? <ChoiceCard message={m} option={picked} who={who} replaced={!standing.has(m.id)} /> : null}
              {hasBubble ? (
                <>
                  {!picked ? (
                    <span className="px-1 text-xs text-slate-500">
                      {m.mine ? (
                        'You'
                      ) : (
                        <>
                          <b className="font-bold text-ink">{m.sender_name}</b> · {agent ? 'Travel agent' : 'Admin'}
                        </>
                      )}{' '}
                      · {formatTime(m.created_at)}
                    </span>
                  ) : null}
                  <div
                    className={`max-w-full ${offer ? 'w-full max-w-[780px] px-3 py-3' : m.traveller_option ? 'w-full px-4 py-3 sm:max-w-[min(640px,90%)]' : 'px-4 py-3 sm:max-w-[min(600px,85%)]'} ${
                      m.mine && !offer
                        ? 'rounded-2xl rounded-tr-md bg-brand text-white'
                        : m.mine
                          ? 'rounded-2xl rounded-tr-md border border-brand/30 bg-white'
                          : 'rounded-2xl rounded-tl-md border border-slate-200 bg-white'
                    } ${picked && m.mine ? 'self-end' : ''}`}
                  >
                    {m.from_traveller ? (
                      <span className={`mb-1 flex items-center gap-1 text-[11px] font-bold ${m.mine ? 'text-white/80' : 'text-sky-800'}`}>
                        <CornerDownRight size={12} /> The traveller’s reply
                      </span>
                    ) : null}
                    {m.body ? (
                      <p className={`whitespace-pre-wrap break-words text-sm leading-relaxed ${m.mine && !offer ? 'text-white' : 'text-slate-700'}`}>{m.body}</p>
                    ) : null}
                    {m.traveller_option ? <PreferredTicket preferred={m.traveller_option} /> : null}
                    {offer ? (
                      <OptionsCard
                        message={m}
                        onChoose={onChoose}
                        canChoose={canChoose && !bookedLegs?.has(m.leg_sequence)}
                        choosingKey={choosingKey}
                        travellerName={travellerName}
                        folded={!latest.has(m.id)}
                        onAsk={onAsk}
                      />
                    ) : null}
                    <FileChips files={m.files} fileUrl={fileUrl} />
                  </div>
                </>
              ) : null}
              {below ? <div className={`w-full ${offer ? 'max-w-[780px]' : 'max-w-[600px]'}`}>{below}</div> : null}
            </li>
          </Fragment>
        );
      })}
    </ol>
  );
}

/**
 * The chat box: a header, the messages scrolling in between (opened at the newest, and following
 * new ones), and the message box pinned under them. Give it a height with `className`.
 * `count`: the number of messages, to follow new ones.
 */
export function ChatPane({ header, notice = null, count, children, footer, className = '' }) {
  const scroller = useRef(null);
  const seen = useRef(null);
  useLayoutEffect(() => {
    const el = scroller.current;
    if (!el || count === undefined) return;
    if (seen.current === null || count > seen.current) el.scrollTop = el.scrollHeight;
    seen.current = count;
  }, [count]);
  return (
    <section className={`flex min-h-0 flex-col overflow-hidden bg-white ${className}`}>
      {header ? <div className="flex flex-none flex-wrap items-center gap-x-3 gap-y-1 border-b border-slate-200 px-4 py-3 sm:px-6">{header}</div> : null}
      {notice}
      <div ref={scroller} className="min-h-0 flex-1 overflow-y-auto bg-slate-50 px-3 py-5 sm:px-6">
        {children}
      </div>
      {footer ? <div className="flex-none border-t border-slate-200 bg-white">{footer}</div> : null}
    </section>
  );
}

/**
 * Text and files. `onSend(body, files)` returns a promise; the box clears once it resolves.
 * `prefill` ({key, text}): puts that text in the box to edit before sending (a new key each time)
 * and focuses it; `banner` shows above the box while it's there; `actions`: more buttons beside
 * the paperclip (the agent's "Send options"). Ctrl+Enter (⌘+Enter) sends; the box grows with the text.
 */
export function MessageComposer({ onSend, busy, placeholder, prefill = null, banner = null, actions = null }) {
  const [body, setBody] = useState('');
  const [files, setFiles] = useState([]);
  const [error, setError] = useState('');
  const input = useRef(null);
  const box = useRef(null);
  const ready = (body.trim() || files.length) && !busy;

  useEffect(() => {
    if (!prefill) return;
    setBody(prefill.text.slice(0, MAX_BODY));
    box.current?.focus({ preventScroll: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- only when a new text is handed over
  }, [prefill?.key]);

  useLayoutEffect(() => {
    const el = box.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, 168)}px`;
  }, [body]);

  function addFiles(list) {
    const next = [...files, ...Array.from(list || [])].slice(0, MAX_FILES);
    if (files.length + (list?.length || 0) > MAX_FILES) setError(`Attach at most ${MAX_FILES} files to a message.`);
    else setError('');
    setFiles(next);
  }

  async function send(e) {
    e?.preventDefault();
    if (!ready) return;
    try {
      await onSend(body.trim(), files);
      setBody('');
      setFiles([]);
      setError('');
    } catch {
      /* the page shows the error; keep what was typed */
    }
  }

  return (
    <form onSubmit={send} className="px-3 py-3 sm:px-6">
      {banner}
      {files.length ? (
        <div className="mb-2 flex flex-wrap gap-1.5">
          {files.map((f, i) => (
            <span key={`${f.name}-${i}`} className="inline-flex max-w-full items-center gap-1 rounded-lg bg-slate-100 py-1 pl-2.5 pr-1 text-xs font-semibold text-slate-700">
              <Paperclip size={12} className="flex-none text-slate-400" />
              <span className="truncate">{f.name}</span>
              <button
                type="button"
                onClick={() => setFiles(files.filter((_, j) => j !== i))}
                className="rounded p-0.5 text-slate-500 hover:bg-slate-200"
                aria-label={`Remove ${f.name}`}
              >
                <X size={12} />
              </button>
            </span>
          ))}
        </div>
      ) : null}
      {error ? <p className="mb-1.5 text-xs font-semibold text-red-600">{error}</p> : null}
      <div className="flex items-end gap-2">
        <input
          ref={input}
          type="file"
          multiple
          accept={ACCEPT}
          className="hidden"
          onChange={(e) => {
            addFiles(e.target.files);
            e.target.value = '';
          }}
        />
        <button
          type="button"
          onClick={() => input.current?.click()}
          disabled={files.length >= MAX_FILES}
          title="Attach a PDF or picture"
          aria-label="Attach a PDF or picture"
          className="grid h-11 w-11 flex-none place-items-center rounded-xl bg-slate-100 text-slate-600 hover:bg-slate-200 disabled:opacity-40"
        >
          <Paperclip size={17} />
        </button>
        {actions}
        <label className="sr-only" htmlFor="conversation-message">Message</label>
        <textarea
          id="conversation-message"
          ref={box}
          value={body}
          onChange={(e) => setBody(e.target.value.slice(0, MAX_BODY))}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) send(e);
          }}
          rows={1}
          placeholder={placeholder}
          className="min-h-[44px] min-w-0 flex-1 resize-none rounded-xl border border-slate-200 px-3.5 py-2.5 text-sm text-ink placeholder:text-slate-400 focus:border-brand focus:outline-none focus:ring-2 focus:ring-brand/20"
        />
        <button
          type="submit"
          disabled={!ready}
          className="inline-flex h-11 flex-none items-center gap-1.5 rounded-xl bg-brand px-4 text-sm font-bold text-white hover:bg-brand/90 disabled:opacity-40"
        >
          <Send size={15} /> <span className="hidden sm:inline">{busy ? 'Sending…' : 'Send'}</span>
        </button>
      </div>
    </form>
  );
}

const OPTION_FIELDS = ['name', 'number', 'from_station', 'depart_date', 'depart_time', 'to_station', 'arrive_date', 'arrive_time', 'fare_type', 'duration', 'travel_class', 'fare_inr'];
const isBlankRow = (row, leg) =>
  !OPTION_FIELDS.some((f) => {
    const v = String(row[f] ?? '').trim();
    // The leg's own cities and date are filled in for every new row — they don't make it a row.
    return v && !(f === 'from_station' && v === leg?.from_city) && !(f === 'to_station' && v === leg?.to_city) && !(f.endsWith('_date') && v === leg?.travel_date);
  });
const CELL = 'w-full rounded-md border border-slate-200 bg-white px-2 py-1.5 text-xs text-ink focus:border-brand focus:outline-none focus:ring-2 focus:ring-brand/20';
// A box the agent has to fix before the options can go.
const CELL_BAD = 'w-full rounded-md border border-red-400 bg-red-50 px-2 py-1.5 text-xs text-ink ring-2 ring-red-200 focus:border-red-500 focus:outline-none focus:ring-2 focus:ring-red-300';
/** A read or pasted row with its duration worked out from the times when it has none. */
const withDuration = (row) => (String(row.duration ?? '').trim() ? row : { ...row, duration: durationBetween(row) });
const isTyping = (el) => el instanceof HTMLElement && (el.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName));

/**
 * The agent sending options for one of their legs not booked yet, laid out like the table they
 * already email: paste it (Ctrl+V anywhere in the dialog) straight from their booking system, Excel
 * or an email, upload or drop a file, or type rows in; check, then send. `legs`: [{seq, heading,
 * from_city, to_city, travel_date, mode}].
 *
 * A usual table is read right here (utils/parseOptionsTable — instant, no cost), whether pasted or
 * in an uploaded Excel/CSV file (`onReadSheet(file)` resolves to the server's {rows, sheet,
 * sheets}, read the same way). Anything else — another layout, plain text, a screenshot or PDF —
 * goes to `onRead({seq, text, file})`, which has Gemini read it and resolves to option rows. The
 * agent can also send a table to Gemini when the instant read got it wrong.
 *
 * The dialog opens compact and widens to the table once there are rows; its body scrolls, the
 * header and the Send button stay put, and the page behind is locked. Esc or a click outside only
 * closes it while it's still empty, so pasted rows are never lost by accident.
 */
export function OptionsComposer({ legs, initialSeq = null, onSend, onRead, onReadSheet, onCancel, busy }) {
  // Opened from a leg's own "Send options": that leg.
  const [seq, setSeq] = useState(legs.some((l) => l.seq === initialSeq) ? initialSeq : (legs[0]?.seq ?? null));
  const leg = legs.find((l) => l.seq === Number(seq)) || legs[0];
  const blank = () => ({
    ...Object.fromEntries(OPTION_FIELDS.map((f) => [f, ''])),
    from_station: leg?.from_city || '',
    to_station: leg?.to_city || '',
    depart_date: leg?.travel_date || '',
    arrive_date: leg?.travel_date || '',
  });
  const [rows, setRows] = useState([]);
  const [body, setBody] = useState('');
  const [note, setNote] = useState(null); // {ok, text, retry?}
  const [reading, setReading] = useState(false);
  // The last table the page read itself, and where its rows went — "Read it with AI instead"
  // replaces exactly those rows.
  const [lastPaste, setLastPaste] = useState(null); // {text, start, count}
  const [dragging, setDragging] = useState(false);
  // The boxes to fix, by row: {0: {duration: 'Give the duration as HH:MM…'}}.
  const [invalid, setInvalid] = useState({});
  const upload = useRef(null);
  const intake = useRef(null);
  const train = leg?.mode === 'TRAIN';
  const year = Number(String(leg?.travel_date || '').slice(0, 4)) || undefined;
  const count = rows.filter((r) => !isBlankRow(r, leg)).length;
  const empty = rows.length === 0;
  const canUpload = Boolean(onRead || onReadSheet);

  useBodyScrollLock(true);
  useEffect(() => intake.current?.focus(), []);

  /**
   * Changes row i. While its duration is empty or still the one worked out from the times, it
   * follows the times; one the agent typed stays. A changed box is no longer marked.
   */
  function patch(i, values) {
    setRows(
      rows.map((r, j) => {
        if (j !== i) return r;
        const next = { ...r, ...values };
        const auto = !String(r.duration ?? '').trim() || r.duration === durationBetween(r);
        if (!('duration' in values) && auto) next.duration = durationBetween(next);
        return next;
      }),
    );
    if (invalid[i]) {
      const left = { ...invalid[i] };
      Object.keys(values).forEach((f) => delete left[f]);
      if (!('duration' in values) && left.duration) delete left.duration;
      if ('number' in values) delete left.name;
      setInvalid({ ...invalid, [i]: left });
    }
  }

  /** The class for one box: red when it has to be fixed. */
  const cls = (i, field, extra = '') => `${invalid[i]?.[field] ? CELL_BAD : CELL} ${extra}`.trim();
  const bad = (i, field) => ({ 'aria-invalid': Boolean(invalid[i]?.[field]) || undefined, title: invalid[i]?.[field] || undefined, id: `option-${i}-${field}` });

  /** Adds read rows (replacing rows[replace.start .. +count] when given); returns where they went. */
  function addRows(found, replace = null) {
    const base = replace ? [...rows.slice(0, replace.start), ...rows.slice(replace.start + replace.count)] : rows;
    const kept = base.filter((r) => !isBlankRow(r, leg));
    const room = MAX_OPTIONS - kept.length;
    const added = found.slice(0, room).map(withDuration);
    setRows([...kept, ...added]);
    setInvalid({});
    return { start: kept.length, count: added.length, cut: found.length > room };
  }

  async function readWithAi({ text = '', file = null, replace = null }) {
    if (!onRead) return;
    setReading(true);
    setNote({ ok: true, text: file ? `Reading ${file.name || 'the screenshot'} with AI…` : 'Reading it with AI…' });
    try {
      const found = await onRead({ seq: Number(seq), text, file });
      const where = addRows(found, replace);
      setLastPaste(null);
      setNote({
        ok: true,
        text: `AI read ${where.count} ${where.count === 1 ? 'option' : 'options'}${where.cut ? ` (only ${MAX_OPTIONS} fit)` : ''}. AI can make mistakes — check every row against your screen before sending.`,
      });
    } catch (err) {
      setNote({ ok: false, text: errorText(err, 'Couldn’t read that. Type the options in instead.') });
    } finally {
      setReading(false);
    }
  }

  /** Rows read here from a table (pasted or from a spreadsheet); else Gemini reads `asText`. */
  function takeTable(found, asText, source) {
    if (found.length) {
      const where = addRows(found);
      setLastPaste(onRead && asText ? { text: asText, start: where.start, count: where.count } : null);
      setNote({
        ok: true,
        retry: Boolean(onRead && asText),
        text: `Read ${where.count} ${where.count === 1 ? 'option' : 'options'} from ${source}${where.cut ? ` (only ${MAX_OPTIONS} fit — the rest were left out)` : ''}. Check them before sending.`,
      });
      return;
    }
    if (onRead && asText) {
      readWithAi({ text: asText.slice(0, 30000) });
      return;
    }
    setNote({ ok: false, text: 'No options found in that. Type them in instead.' });
  }

  /** An uploaded, dropped or pasted file: a spreadsheet is opened on the server and read here; a screenshot or PDF goes to Gemini. */
  async function onFile(file) {
    if (!file || reading) return;
    if (/\.(xlsx|xlsm|xls|csv)$/i.test(file.name || '')) {
      if (!onReadSheet) return;
      setReading(true);
      setNote({ ok: true, text: `Opening ${file.name}…` });
      let sheet;
      try {
        sheet = await onReadSheet(file);
      } catch (err) {
        setNote({ ok: false, text: errorText(err, 'Couldn’t open that spreadsheet. Paste the table instead.') });
        return;
      } finally {
        setReading(false);
      }
      const source = sheet.sheets > 1 && sheet.sheet ? `${file.name} (sheet “${sheet.sheet}”)` : file.name;
      takeTable(optionsFromRows(sheet.rows, { year }), sheet.rows.map((cells) => cells.join('\t')).join('\n'), source);
      return;
    }
    if (onRead) readWithAi({ file });
  }

  // Ctrl+V anywhere in the dialog reads the clipboard — except into a field being typed in.
  const onPasteRef = useRef(null);
  onPasteRef.current = (e) => {
    if (isTyping(e.target) || reading) return;
    e.preventDefault();
    const file = Array.from(e.clipboardData?.files || [])[0];
    if (file) {
      onFile(file);
      return;
    }
    const html = e.clipboardData?.getData('text/html') || '';
    const plain = e.clipboardData?.getData('text/plain') || '';
    // What Gemini is given: the plain text, or the HTML table's cells as tab-separated lines.
    const asText = plain.trim() || rowsFromHtml(html).map((cells) => cells.join('\t')).join('\n');
    takeTable(optionsFromClipboard({ html, text: plain }, { year }), asText, 'your table');
  };
  useEffect(() => {
    const paste = (e) => onPasteRef.current(e);
    window.addEventListener('paste', paste);
    return () => window.removeEventListener('paste', paste);
  }, []);

  useEffect(() => {
    const onKey = (e) => e.key === 'Escape' && empty && onCancel();
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onCancel, empty]);

  async function send(e) {
    e.preventDefault();
    const filled = rows.filter((r) => !isBlankRow(r, leg));
    if (!filled.length) return setNote({ ok: false, text: 'Paste the options table, or type at least one option in.' });
    // Check every row as the server will, and mark the boxes to fix instead of sending.
    const found = {};
    filled.forEach((r) => {
      const problems = optionRowProblems(r, { train });
      if (Object.keys(problems).length) found[rows.indexOf(r)] = problems;
    });
    const firstRow = Object.keys(found).map(Number).sort((a, b) => a - b)[0];
    if (firstRow !== undefined) {
      setInvalid(found);
      const [field, message] = Object.entries(found[firstRow])[0];
      const more = Object.values(found).reduce((n, p) => n + Object.keys(p).length, 0) - 1;
      setNote({ ok: false, text: `Row ${firstRow + 1}: ${message}.${more ? ` ${more} more ${more === 1 ? 'box is' : 'boxes are'} marked in red.` : ''}` });
      document.getElementById(`option-${firstRow}-${field}`)?.focus();
      return;
    }
    try {
      await onSend(Number(seq), filled, body.trim());
    } catch (err) {
      const detail = errorText(err, 'Couldn’t send the options. Check the rows and try again.');
      const problem = problemFromServer(detail);
      const row = problem ? rows.indexOf(filled[problem.option - 1]) : -1;
      if (row >= 0) {
        setInvalid({ [row]: { [problem.field]: detail.replace(/^Option \d+: /, '') } });
        setNote({ ok: false, text: `Row ${row + 1}: ${detail.replace(/^Option \d+: /, '')}` });
        document.getElementById(`option-${row}-${problem.field}`)?.focus();
      } else {
        setNote({ ok: false, text: detail });
      }
    }
  }

  const dropProps = {
    onDragOver: (e) => {
      e.preventDefault();
      setDragging(true);
    },
    onDragLeave: (e) => {
      if (!e.currentTarget.contains(e.relatedTarget)) setDragging(false);
    },
    onDrop: (e) => {
      e.preventDefault();
      setDragging(false);
      onFile(e.dataTransfer.files?.[0]);
    },
  };

  const uploadButton = (label, className) =>
    canUpload ? (
      <button type="button" onClick={() => upload.current?.click()} disabled={reading} className={className}>
        <Paperclip size={14} /> {label}
      </button>
    ) : null;

  // Portaled to <body>: under the page's enter animation (a transform) `fixed inset-0` would cover
  // only that ancestor, leaving a strip of the page showing above the backdrop. z-[55]: above the
  // page, below toasts (z-60).
  return createPortal(
    <div
      className="fixed inset-0 z-[55] flex items-center justify-center bg-slate-900/50 p-3 backdrop-blur-[2px] sm:p-6"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget && empty) onCancel();
      }}
    >
      <form
        onSubmit={send}
        role="dialog"
        aria-modal="true"
        aria-labelledby="options-dialog-title"
        {...dropProps}
        className={`relative flex max-h-full w-full flex-col overflow-hidden rounded-2xl bg-white shadow-2xl transition-[max-width] duration-300 ease-out ${
          empty ? 'max-w-[640px]' : 'max-w-[1320px]'
        }`}
      >
        <input
          ref={upload}
          type="file"
          accept={[onReadSheet ? '.xlsx,.xlsm,.xls,.csv' : '', onRead ? '.png,.jpg,.jpeg,.heic,.pdf' : ''].filter(Boolean).join(',')}
          className="hidden"
          onChange={(e) => {
            const file = e.target.files?.[0];
            e.target.value = '';
            onFile(file);
          }}
        />

        <header className="flex items-start justify-between gap-4 border-b border-slate-100 px-5 pb-4 pt-5 sm:px-6">
          <div className="min-w-0">
            <h3 id="options-dialog-title" className="text-lg font-extrabold text-ink">
              Send {train ? 'train' : 'flight'} options
            </h3>
            {legs.length > 1 ? (
              <select
                value={seq ?? ''}
                onChange={(e) => {
                  setSeq(Number(e.target.value));
                  setRows([]);
                  setNote(null);
                  setLastPaste(null);
                }}
                aria-label="Which journey these options are for"
                className="mt-1.5 max-w-full rounded-lg border border-slate-200 bg-white py-1.5 pl-2.5 pr-8 text-sm font-semibold text-slate-700 focus:border-brand focus:outline-none focus:ring-2 focus:ring-brand/20"
              >
                {legs.map((l) => (
                  <option key={l.seq} value={l.seq}>
                    {l.heading}, {formatWeekdayDate(l.travel_date)}
                  </option>
                ))}
              </select>
            ) : (
              <p className="mt-0.5 text-sm font-semibold text-slate-600">
                {leg?.heading}
                <span className="font-normal text-slate-500">, {formatWeekdayDate(leg?.travel_date)}</span>
              </p>
            )}
          </div>
          <button type="button" onClick={onCancel} className="-mr-1.5 rounded-lg p-1.5 text-slate-400 hover:bg-slate-100 hover:text-slate-600" aria-label="Close">
            <X size={18} />
          </button>
        </header>

        <div className="min-h-0 flex-1 space-y-4 overflow-y-auto overscroll-contain px-5 py-5 sm:px-6">
          {empty ? (
            <div
              ref={intake}
              tabIndex={-1}
              className={`flex flex-col items-center rounded-2xl border-2 border-dashed px-6 py-9 text-center outline-none transition-colors ${
                dragging ? 'border-brand bg-brand/[0.06]' : 'border-slate-200 bg-slate-50/60'
              }`}
            >
              <span className="grid h-12 w-12 place-items-center rounded-full bg-brand/10 text-brand">
                {reading ? <Loader2 size={22} className="animate-spin" /> : <ClipboardPaste size={22} />}
              </span>
              {reading ? (
                <p className="mt-4 text-[15px] font-bold text-ink">{note?.text || 'Reading…'}</p>
              ) : (
                <>
                  <p className="mt-4 text-[15px] font-bold text-ink">
                    Press <kbd className="rounded-md border border-slate-300 bg-white px-1.5 py-0.5 font-sans text-[13px] shadow-[0_1px_0_#cbd5e1]">Ctrl</kbd>{' '}
                    + <kbd className="rounded-md border border-slate-300 bg-white px-1.5 py-0.5 font-sans text-[13px] shadow-[0_1px_0_#cbd5e1]">V</kbd> to paste your options table
                  </p>
                  <p className="mt-1.5 max-w-sm text-[13px] leading-relaxed text-slate-500">
                    Copy it from your booking system, Excel or an email, heading row included. Every row fills in for you to check.
                  </p>
                  <div className="mt-5 flex flex-wrap items-center justify-center gap-2">
                    {uploadButton(
                      'Upload a file',
                      'inline-flex items-center gap-1.5 rounded-lg bg-brand px-3.5 py-2 text-sm font-bold text-white hover:bg-brand/90 disabled:opacity-50',
                    )}
                    <button
                      type="button"
                      onClick={() => setRows([blank()])}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3.5 py-2 text-sm font-bold text-slate-700 hover:bg-slate-50"
                    >
                      <Plus size={14} /> Type them in
                    </button>
                  </div>
                  {canUpload ? (
                    <p className="mt-3 text-xs text-slate-400">
                      Excel or CSV, or a screenshot or PDF {onRead ? '(read by AI)' : ''} — or drop it here.
                    </p>
                  ) : null}
                </>
              )}
            </div>
          ) : null}

          {note && !(empty && reading) ? (
            <div
              role="status"
              className={`flex flex-wrap items-center gap-x-3 gap-y-1 rounded-xl px-3.5 py-2.5 text-[13px] ${
                note.ok ? 'bg-emerald-50 text-emerald-900' : 'bg-red-50 text-red-800'
              }`}
            >
              {reading ? <Loader2 size={14} className="animate-spin" /> : note.ok ? <CheckCircle2 size={15} className="text-emerald-600" /> : null}
              <span className="font-semibold">{note.text}</span>
              {note.retry && lastPaste && !reading ? (
                <button
                  type="button"
                  onClick={() => readWithAi({ text: lastPaste.text, replace: lastPaste })}
                  className="inline-flex items-center gap-1 font-bold text-brand underline-offset-2 hover:underline"
                >
                  <Sparkles size={13} /> Not right? Read it with AI instead
                </button>
              ) : null}
            </div>
          ) : null}

          {!empty ? (
            <>
              <div className={`overflow-x-auto rounded-xl border ${dragging ? 'border-brand' : 'border-slate-200'}`}>
                <table className="w-full min-w-[1230px] table-fixed text-left text-xs">
                  <thead className="border-b border-slate-200 bg-slate-50 text-xs font-semibold text-slate-500">
                    <tr>
                      <th className="w-9 px-2 py-2.5 text-center">#</th>
                      <th className="w-[150px] px-1.5 py-2.5">{train ? 'Train' : 'Airline'}</th>
                      <th className="w-[84px] px-1.5 py-2.5">Number</th>
                      <th className="w-[120px] px-1.5 py-2.5">From</th>
                      <th className="w-[136px] px-1.5 py-2.5">Departs</th>
                      <th className="w-[120px] px-1.5 py-2.5">To</th>
                      <th className="w-[136px] px-1.5 py-2.5">Arrives</th>
                      <th className="w-[150px] px-1.5 py-2.5">Fare type</th>
                      <th className="w-[74px] px-1.5 py-2.5">Duration</th>
                      <th className="w-[96px] px-1.5 py-2.5">Class</th>
                      <th className="w-[100px] px-1.5 py-2.5 text-right">Fare (₹)</th>
                      <th className="w-9 px-1 py-2.5" aria-label="Remove" />
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {rows.map((r, i) => (
                      <tr key={i} className="align-top">
                        <td className="px-2 py-2 pt-3.5 text-center font-semibold text-slate-400">{i + 1}</td>
                        <td className="px-1.5 py-2"><input {...bad(i, 'name')} value={r.name} maxLength={80} onChange={(e) => patch(i, { name: e.target.value })} className={cls(i, 'name')} placeholder={train ? 'Lucknow Mail' : 'Air India'} aria-label={`Row ${i + 1} ${train ? 'train' : 'airline'}`} /></td>
                        <td className="px-1.5 py-2"><input value={r.number} maxLength={32} onChange={(e) => patch(i, { number: e.target.value })} className={cls(i, 'name')} placeholder={train ? '12229' : '2499'} aria-label={`Row ${i + 1} number`} /></td>
                        <td className="px-1.5 py-2"><input value={r.from_station} maxLength={80} onChange={(e) => patch(i, { from_station: e.target.value })} className={CELL} placeholder="Delhi (T3)" aria-label={`Row ${i + 1} from`} /></td>
                        <td className="space-y-1 px-1.5 py-2">
                          <DateInput value={r.depart_date} onChange={(e) => patch(i, { depart_date: e.target.value })} className={cls(i, 'depart_date')} aria-label={`Row ${i + 1} departure date`} />
                          <input {...bad(i, 'depart_time')} type="time" value={r.depart_time} onChange={(e) => patch(i, { depart_time: e.target.value })} className={cls(i, 'depart_time')} aria-label={`Row ${i + 1} departure time`} />
                        </td>
                        <td className="px-1.5 py-2"><input value={r.to_station} maxLength={80} onChange={(e) => patch(i, { to_station: e.target.value })} className={CELL} placeholder="Lucknow (T3)" aria-label={`Row ${i + 1} to`} /></td>
                        <td className="space-y-1 px-1.5 py-2">
                          <DateInput value={r.arrive_date} onChange={(e) => patch(i, { arrive_date: e.target.value })} className={cls(i, 'arrive_date')} aria-label={`Row ${i + 1} arrival date`} />
                          <input {...bad(i, 'arrive_time')} type="time" value={r.arrive_time} onChange={(e) => patch(i, { arrive_time: e.target.value })} className={cls(i, 'arrive_time')} aria-label={`Row ${i + 1} arrival time`} />
                        </td>
                        <td className="px-1.5 py-2"><input value={r.fare_type} maxLength={60} onChange={(e) => patch(i, { fare_type: e.target.value })} className={CELL} placeholder="Corporate Fare" aria-label={`Row ${i + 1} fare type`} /></td>
                        <td className="px-1.5 py-2"><input {...bad(i, 'duration')} value={r.duration} maxLength={5} onChange={(e) => patch(i, { duration: e.target.value })} className={cls(i, 'duration', 'tabular-nums')} placeholder="HH:MM" aria-label={`Row ${i + 1} duration`} /></td>
                        <td className="px-1.5 py-2"><input value={r.travel_class} maxLength={40} onChange={(e) => patch(i, { travel_class: e.target.value })} className={CELL} placeholder={train ? '3A' : 'Economy'} aria-label={`Row ${i + 1} class`} /></td>
                        <td className="px-1.5 py-2"><input inputMode="decimal" value={r.fare_inr} onChange={(e) => patch(i, { fare_inr: e.target.value.replace(/[^\d.,]/g, '') })} className={cls(i, 'fare_inr', 'text-right tabular-nums')} {...bad(i, 'fare_inr')} placeholder="10309.00" aria-label={`Row ${i + 1} fare`} /></td>
                        <td className="px-1 py-2">
                          <button type="button" onClick={() => {
                              setRows(rows.filter((_, j) => j !== i));
                              setInvalid({});
                            }} className="mt-0.5 rounded-md p-1.5 text-slate-400 hover:bg-red-50 hover:text-red-600" aria-label={`Remove row ${i + 1}`}>
                            <Trash2 size={13} />
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-[13px]">
                {rows.length < MAX_OPTIONS ? (
                  <button type="button" onClick={() => setRows([...rows, blank()])} className="inline-flex items-center gap-1.5 font-bold text-brand hover:underline">
                    <Plus size={14} /> Add a row
                  </button>
                ) : null}
                {uploadButton('Add from a file', 'inline-flex items-center gap-1.5 font-bold text-slate-600 hover:text-ink disabled:opacity-50')}
                <span className="text-slate-400">or press Ctrl+V to add another table</span>
              </div>
              <label className="block">
                <span className="text-[13px] font-semibold text-slate-600">Message to the company (optional)</span>
                <textarea
                  value={body}
                  maxLength={MAX_BODY}
                  onChange={(e) => setBody(e.target.value)}
                  rows={2}
                  className="mt-1.5 w-full rounded-xl border border-slate-200 px-3 py-2 text-sm text-ink placeholder:text-slate-400 focus:border-brand focus:outline-none focus:ring-2 focus:ring-brand/20"
                  placeholder={`Dear Sir, please find the ${train ? 'train' : 'flight'} options below.`}
                />
              </label>
            </>
          ) : null}
        </div>

        <footer className="flex items-center justify-between gap-3 border-t border-slate-100 bg-white px-5 py-3.5 sm:px-6">
          <span className="text-xs text-slate-500">{empty ? '' : `${count} of up to ${MAX_OPTIONS} options`}</span>
          <div className="flex items-center gap-2">
            <button type="button" onClick={onCancel} className="rounded-lg px-4 py-2 text-sm font-bold text-slate-600 hover:bg-slate-100">
              Cancel
            </button>
            <button
              type="submit"
              disabled={busy || reading || !count}
              className="inline-flex items-center gap-1.5 rounded-lg bg-brand px-4 py-2 text-sm font-bold text-white hover:bg-brand/90 disabled:cursor-not-allowed disabled:opacity-40"
            >
              <Send size={14} /> {busy ? 'Sending…' : count ? `Send ${count} ${count === 1 ? 'option' : 'options'}` : 'Send options'}
            </button>
          </div>
        </footer>
      </form>
    </div>,
    document.body,
  );
}
