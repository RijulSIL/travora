import { CheckCircle2, ClipboardPaste, CornerDownRight, FileText, Loader2, Paperclip, Plus, Send, Sparkles, Ticket, Trash2, X } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';

import { formatDate, formatDatetime, formatWeekdayDate } from '../../utils/formatters';
import useBodyScrollLock from '../../hooks/useBodyScrollLock';
import DateInput from '../ui/DateInput';
import { optionsFromClipboard, optionsFromRows, rowsFromHtml } from '../../utils/parseOptionsTable';

/**
 * The booking conversation between the admins and one travel agent (backend:
 * agent_conversation_service). Shared by the agent's booking page (/book/:token) and the admin's
 * private page (/agent-messages/:token) — neither signs in, so both talk to the public API with a
 * plain axios instance, never services/api.js.
 *
 * Ticket options follow the table agents already send by email: Flight No | From | Departure | To |
 * Arrival | Fare Type | Duration | Class | Fare, under a heading like "Outbound: Delhi – Lucknow".
 *
 * On the admin's page an agent's message can also be sent to the traveller, and their reply passed
 * on to the agent (AdminConversationPage, through `renderBelow` and the composer's `prefill`).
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

/** ₹10,309.00 — rupees and paise, as agents quote fares. */
export const fareText = (n) =>
  typeof n === 'number' ? `₹${n.toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}` : '';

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

const initials = (name) =>
  (name || '?')
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((w) => w[0].toUpperCase())
    .join('');

function FileChips({ files, fileUrl }) {
  if (!files?.length) return null;
  return (
    <div className="mt-2.5 flex flex-wrap gap-1.5">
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

/** Where and when one end of a flight is: the time, the airport/station, and the date only when it isn't the leg's day. */
function End({ time, station, day, legDate, nextDay }) {
  return (
    <>
      <p className="text-[13px] font-bold tabular-nums text-ink">
        {time || '—'}
        {nextDay ? <span className="ml-1 align-top text-[10px] font-bold text-amber-700">+1</span> : null}
      </p>
      {station ? <p className="text-slate-500">{station}</p> : null}
      {day && day !== legDate ? <p className="text-slate-500">{formatDate(day)}</p> : null}
    </>
  );
}

function OptionsCard({ message, onChoose, canChoose, choosingKey, travellerName }) {
  const tags = message.option_tags || [];
  const legDate = message.leg_date || null;
  return (
    <div className="mt-2.5 overflow-hidden rounded-xl border border-slate-200 bg-white">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 border-b border-slate-100 bg-slate-50 px-3 py-2">
        <Ticket size={13} className="text-brand" />
        <span className="text-[11px] font-bold uppercase tracking-wide text-brand">
          {message.options.length} {message.options.length === 1 ? 'option' : 'options'}
        </span>
        {message.leg_heading ? <span className="text-xs font-bold text-ink">{message.leg_heading}</span> : null}
        {legDate ? <span className="text-xs text-slate-500">{formatWeekdayDate(legDate)}</span> : null}
      </div>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[580px] text-left text-xs">
          <thead className="text-[10.5px] font-bold uppercase tracking-wide text-slate-400">
            <tr className="border-b border-slate-100">
              <th className="w-8 px-3 py-2">#</th>
              <th className="px-2 py-2">Flight</th>
              <th className="px-2 py-2">Departs</th>
              <th className="px-2 py-2">Arrives</th>
              <th className="px-2 py-2">Duration</th>
              <th className="px-3 py-2 text-right">Fare</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {message.options.map((o, i) => {
              const chosen = message.chosen_index === i;
              const key = `${message.id}:${i}`;
              const tag = tags[i] || {};
              // Admins only: the traveller said they'd prefer this one (never sent to the agent).
              const preferred = message.traveller_pref_index === i;
              const nextDay = Boolean(o.depart_date && o.arrive_date && o.arrive_date > o.depart_date);
              return (
                <tr key={key} className={`align-top ${chosen ? 'bg-emerald-50/80' : ''}`}>
                  <td className="px-3 py-2.5 font-bold text-slate-400">{i + 1}</td>
                  <td className="px-2 py-2.5">
                    <p className="text-[13px] font-bold text-ink">{[o.name, o.number].filter(Boolean).join(' ') || 'Option'}</p>
                    {o.travel_class || o.fare_type ? <p className="text-slate-500">{[o.travel_class, o.fare_type].filter(Boolean).join(' · ')}</p> : null}
                    {o.note ? <p className="italic text-slate-500">{o.note}</p> : null}
                    {tag.lowest || tag.traveller_rank || preferred ? (
                      <div className="mt-1 flex flex-wrap gap-1">
                        {preferred ? (
                          <span className="rounded-full bg-sky-100 px-1.5 py-px text-[10px] font-bold text-sky-800">
                            {travellerName || 'Traveller'} prefers this
                          </span>
                        ) : null}
                        {tag.traveller_rank ? (
                          <span className="rounded-full bg-brand/10 px-1.5 py-px text-[10px] font-bold text-brand">Traveller’s {RANK[tag.traveller_rank - 1]} choice</span>
                        ) : null}
                        {tag.lowest ? <span className="rounded-full bg-emerald-100 px-1.5 py-px text-[10px] font-bold text-emerald-800">Lowest fare</span> : null}
                      </div>
                    ) : null}
                    {chosen ? (
                      <p className="mt-1 inline-flex items-center gap-1 text-[11px] font-bold text-emerald-700">
                        <CheckCircle2 size={12} /> Chosen by {message.chosen_by}
                      </p>
                    ) : null}
                  </td>
                  <td className="px-2 py-2.5">
                    <End time={o.depart_time} station={o.from_station} day={o.depart_date} legDate={legDate} />
                  </td>
                  <td className="px-2 py-2.5">
                    <End time={o.arrive_time} station={o.to_station} day={o.arrive_date} legDate={legDate} nextDay={nextDay} />
                  </td>
                  <td className="px-2 py-2.5 tabular-nums text-slate-600">{o.duration || '—'}</td>
                  <td className="px-3 py-2.5 text-right">
                    <p className="text-[13px] font-extrabold tabular-nums text-ink">{fareText(o.fare_inr) || '—'}</p>
                    {canChoose && !chosen ? (
                      <button
                        type="button"
                        onClick={() => onChoose(message.id, i)}
                        disabled={Boolean(choosingKey)}
                        className="mt-1.5 whitespace-nowrap rounded-lg bg-brand px-2.5 py-1 text-[11px] font-bold text-white hover:bg-brand/90 disabled:opacity-50"
                      >
                        {choosingKey === key ? 'Sending…' : 'Book this one'}
                      </button>
                    ) : null}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}

/**
 * The messages, oldest first, like an email thread. `onChoose(messageId, index)`: the admin's
 * "Book this one" on an offer (only shown when `canChoose` and the offer's leg isn't booked yet —
 * `bookedLegs`, a Set of leg numbers). `renderBelow(message)`: anything to show under a message
 * (the admin's "Send to employee" and the traveller's reply); `travellerName` labels the option
 * the traveller said they'd prefer.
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
}) {
  if (!messages.length) {
    return <p className="rounded-xl border border-dashed border-slate-200 bg-white px-4 py-8 text-center text-sm text-slate-500">{emptyText}</p>;
  }
  return (
    <ol className="space-y-3">
      {messages.map((m) => {
        const agent = m.sender === 'AGENT';
        const picked = m.kind === 'CHOICE' && m.chosen_option ? optionParts(m.chosen_option) : null;
        return (
          // Solid backgrounds: the page's floating dots would show through a see-through tint.
          <li key={m.id} className={`rounded-2xl border px-4 py-3.5 ${m.mine ? 'border-brand/25 bg-[#f3f8f6]' : 'border-slate-200 bg-white'}`}>
            <div className="flex items-start gap-2.5">
              <span
                className={`grid h-8 w-8 flex-none place-items-center rounded-full text-[11px] font-extrabold ${agent ? 'bg-amber-100 text-amber-800' : 'bg-brand/10 text-brand'}`}
                aria-hidden="true"
              >
                {initials(m.sender_name)}
              </span>
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-baseline justify-between gap-x-3">
                  <p className="text-sm font-bold text-ink">
                    {m.mine ? 'You' : m.sender_name}
                    <span className="ml-1.5 text-[11px] font-semibold text-slate-400">{agent ? 'Travel agent' : 'Admin'}</span>
                  </p>
                  <time className="text-[11px] text-slate-400 tabular-nums">{formatDatetime(m.created_at)}</time>
                </div>
                {m.from_traveller ? (
                  <p className="mt-1 inline-flex items-center gap-1 rounded-full bg-sky-50 px-2 py-0.5 text-[11px] font-bold text-sky-800">
                    <CornerDownRight size={12} /> Passing on the traveller’s reply
                  </p>
                ) : null}
                {picked ? (
                  <p className="mt-1.5 flex items-start gap-1.5 rounded-lg bg-emerald-50 px-2.5 py-2 text-sm text-emerald-900">
                    <CheckCircle2 size={15} className="mt-0.5 flex-none text-emerald-600" />
                    <span>
                      Chose option {m.option_index + 1}
                      {m.leg_label ? ` for ${m.leg_label}` : ''}: <b>{picked.name}</b>
                      {picked.details ? ` · ${picked.details}` : ''}
                      {picked.fare ? ` · ${picked.fare}` : ''}
                    </span>
                  </p>
                ) : null}
                {m.body ? <p className="mt-1.5 whitespace-pre-wrap break-words text-sm leading-relaxed text-slate-700">{m.body}</p> : null}
                {m.kind === 'OPTIONS' ? (
                  <OptionsCard
                    message={m}
                    onChoose={onChoose}
                    canChoose={canChoose && !bookedLegs?.has(m.leg_sequence)}
                    choosingKey={choosingKey}
                    travellerName={travellerName}
                  />
                ) : null}
                <FileChips files={m.files} fileUrl={fileUrl} />
                {renderBelow ? renderBelow(m) : null}
              </div>
            </div>
          </li>
        );
      })}
    </ol>
  );
}

/**
 * Text and files. `onSend(body, files)` returns a promise; the box clears once it resolves.
 * `prefill` ({key, text}): puts that text in the box to edit before sending (a new key each time),
 * scrolls to it and focuses it; `banner` shows above the box while it's there.
 */
export function MessageComposer({ onSend, busy, placeholder, prefill = null, banner = null }) {
  const [body, setBody] = useState('');
  const [files, setFiles] = useState([]);
  const [error, setError] = useState('');
  const input = useRef(null);
  const box = useRef(null);
  const ready = (body.trim() || files.length) && !busy;

  useEffect(() => {
    if (!prefill) return;
    setBody(prefill.text.slice(0, MAX_BODY));
    const textarea = box.current;
    if (!textarea) return;
    textarea.scrollIntoView({ behavior: 'smooth', block: 'center' });
    textarea.focus({ preventScroll: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- only when a new text is handed over
  }, [prefill?.key]);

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
    <form onSubmit={send} className="rounded-2xl border border-slate-200 bg-white p-3 shadow-sm">
      {banner}
      <label className="sr-only" htmlFor="conversation-message">Message</label>
      <textarea
        id="conversation-message"
        ref={box}
        value={body}
        onChange={(e) => setBody(e.target.value.slice(0, MAX_BODY))}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) send(e);
        }}
        rows={3}
        placeholder={placeholder}
        className="w-full resize-y rounded-xl border border-slate-200 px-3 py-2 text-sm text-ink placeholder:text-slate-400 focus:border-brand focus:outline-none focus:ring-2 focus:ring-brand/20"
      />
      {files.length ? (
        <div className="mt-2 flex flex-wrap gap-1.5">
          {files.map((f, i) => (
            <span key={`${f.name}-${i}`} className="inline-flex max-w-full items-center gap-1 rounded-lg bg-slate-100 py-1 pl-2.5 pr-1 text-xs font-semibold text-slate-700">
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
      {error ? <p className="mt-1.5 text-xs font-semibold text-red-600">{error}</p> : null}
      <div className="mt-2 flex items-center justify-between gap-2">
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
          className="inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-bold text-slate-600 hover:bg-slate-100 disabled:opacity-40"
        >
          <Paperclip size={14} /> Attach (PDF or image)
        </button>
        <button
          type="submit"
          disabled={!ready}
          className="inline-flex items-center gap-1.5 rounded-lg bg-brand px-4 py-2 text-sm font-bold text-white hover:bg-brand/90 disabled:opacity-40"
        >
          <Send size={14} /> {busy ? 'Sending…' : 'Send'}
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
export function OptionsComposer({ legs, onSend, onRead, onReadSheet, onCancel, busy }) {
  const [seq, setSeq] = useState(legs[0]?.seq ?? null);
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
  const upload = useRef(null);
  const intake = useRef(null);
  const train = leg?.mode === 'TRAIN';
  const year = Number(String(leg?.travel_date || '').slice(0, 4)) || undefined;
  const count = rows.filter((r) => !isBlankRow(r, leg)).length;
  const empty = rows.length === 0;
  const canUpload = Boolean(onRead || onReadSheet);

  useBodyScrollLock(true);
  useEffect(() => intake.current?.focus(), []);

  const patch = (i, values) => setRows(rows.map((r, j) => (j === i ? { ...r, ...values } : r)));

  /** Adds read rows (replacing rows[replace.start .. +count] when given); returns where they went. */
  function addRows(found, replace = null) {
    const base = replace ? [...rows.slice(0, replace.start), ...rows.slice(replace.start + replace.count)] : rows;
    const kept = base.filter((r) => !isBlankRow(r, leg));
    const room = MAX_OPTIONS - kept.length;
    const added = found.slice(0, room);
    setRows([...kept, ...added]);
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
    const unnamed = filled.findIndex((r) => !String(r.name).trim() && !String(r.number).trim());
    if (unnamed >= 0) return setNote({ ok: false, text: `Row ${rows.indexOf(filled[unnamed]) + 1}: give the ${train ? 'train' : 'airline'} or its number.` });
    try {
      await onSend(Number(seq), filled, body.trim());
    } catch (err) {
      setNote({ ok: false, text: errorText(err, 'Couldn’t send the options. Check the rows and try again.') });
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
                        <td className="px-1.5 py-2"><input value={r.name} maxLength={80} onChange={(e) => patch(i, { name: e.target.value })} className={CELL} placeholder={train ? 'Lucknow Mail' : 'Air India'} aria-label={`Row ${i + 1} ${train ? 'train' : 'airline'}`} /></td>
                        <td className="px-1.5 py-2"><input value={r.number} maxLength={32} onChange={(e) => patch(i, { number: e.target.value })} className={CELL} placeholder={train ? '12229' : '2499'} aria-label={`Row ${i + 1} number`} /></td>
                        <td className="px-1.5 py-2"><input value={r.from_station} maxLength={80} onChange={(e) => patch(i, { from_station: e.target.value })} className={CELL} placeholder="Delhi (T3)" aria-label={`Row ${i + 1} from`} /></td>
                        <td className="space-y-1 px-1.5 py-2">
                          <DateInput value={r.depart_date} onChange={(e) => patch(i, { depart_date: e.target.value })} className={CELL} aria-label={`Row ${i + 1} departure date`} />
                          <input type="time" value={r.depart_time} onChange={(e) => patch(i, { depart_time: e.target.value })} className={CELL} aria-label={`Row ${i + 1} departure time`} />
                        </td>
                        <td className="px-1.5 py-2"><input value={r.to_station} maxLength={80} onChange={(e) => patch(i, { to_station: e.target.value })} className={CELL} placeholder="Lucknow (T3)" aria-label={`Row ${i + 1} to`} /></td>
                        <td className="space-y-1 px-1.5 py-2">
                          <DateInput value={r.arrive_date} onChange={(e) => patch(i, { arrive_date: e.target.value })} className={CELL} aria-label={`Row ${i + 1} arrival date`} />
                          <input type="time" value={r.arrive_time} onChange={(e) => patch(i, { arrive_time: e.target.value })} className={CELL} aria-label={`Row ${i + 1} arrival time`} />
                        </td>
                        <td className="px-1.5 py-2"><input value={r.fare_type} maxLength={60} onChange={(e) => patch(i, { fare_type: e.target.value })} className={CELL} placeholder="Corporate Fare" aria-label={`Row ${i + 1} fare type`} /></td>
                        <td className="px-1.5 py-2"><input value={r.duration} maxLength={5} onChange={(e) => patch(i, { duration: e.target.value })} className={CELL} placeholder="auto" aria-label={`Row ${i + 1} duration`} /></td>
                        <td className="px-1.5 py-2"><input value={r.travel_class} maxLength={40} onChange={(e) => patch(i, { travel_class: e.target.value })} className={CELL} placeholder={train ? '3A' : 'Economy'} aria-label={`Row ${i + 1} class`} /></td>
                        <td className="px-1.5 py-2"><input inputMode="decimal" value={r.fare_inr} onChange={(e) => patch(i, { fare_inr: e.target.value.replace(/[^\d.,]/g, '') })} className={`${CELL} text-right tabular-nums`} placeholder="10309.00" aria-label={`Row ${i + 1} fare`} /></td>
                        <td className="px-1 py-2">
                          <button type="button" onClick={() => setRows(rows.filter((_, j) => j !== i))} className="mt-0.5 rounded-md p-1.5 text-slate-400 hover:bg-red-50 hover:text-red-600" aria-label={`Remove row ${i + 1}`}>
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
