import axios from 'axios';
import { AlertTriangle, CalendarDays, CheckCircle2, ChevronDown, Clock, IdCard, Lock, MessageSquare, ShieldCheck, Ticket, Upload } from 'lucide-react';
import { useCallback, useEffect, useRef, useState } from 'react';
import { useParams, useSearchParams } from 'react-router-dom';

import { ChatPane, MessageComposer, MessageThread, OptionsComposer, legHeading, optionParts } from '../../components/agentChat/Conversation';
import SegmentUploadForm, { EMPTY_UPLOAD_FIELDS, ModeIcon, TravelerPick } from '../../components/travel/SegmentUploadForm';
import { alsoFromRead, alsoSeqs, appendAlsoLegs, fareProblem } from '../../components/travel/sharedTicket';
import { TicketTasksSection } from '../../components/travel/TicketTaskForm';
import { CANCEL, taskFormData } from '../../components/travel/ticketTask';
import { BookingInvalidNotice, TripChanges } from '../../components/travel/TripChanges';
import useToast from '../../hooks/useToast';
import { formatDate, formatDatetime, formatWeekdayDate } from '../../utils/formatters';

/**
 * The travel agent's public, unauthenticated booking page: /book/:token. No login, no sidebar, no
 * app shell — the emailed link itself is the only credential. Everything here is scoped to the
 * one request the token was issued for; the server never takes a request id from this page, only
 * the token in the URL (see app/api/v1/public_travel_booking.py).
 *
 * A plain axios instance is used instead of services/api.js on purpose: that instance attaches an
 * Authorization header from the signed-in session and redirects to /login on a 401 from its
 * interceptor — neither of which applies to a page a signed-out browser must be able to use.
 */
const PUBLIC_API_BASE = `${(import.meta.env.VITE_API_BASE_URL || 'http://localhost:9200/api/v1/').replace(/\/$/, '')}/public/travel-booking`;

function errorText(err, fallback) {
  const detail = err?.response?.data?.detail;
  return typeof detail === 'string' ? detail : fallback;
}

const TRIP_TYPE_LABEL = { ONE_WAY: 'One way', ROUND_TRIP: 'Round trip', MULTI_CITY: 'Multi-city' };
// Whose link this is: the flight agent sees only the trip's flight legs, the train agent its train
// legs (ALL: a link sent before agents were split, every leg).
const AGENT_BOOKING_LABEL = { FLIGHT: 'Flight booking', TRAIN: 'Train booking' };
const MODE_LABEL = { TRAIN: 'Train', FLIGHT: 'Flight', BUS: 'Bus' };
const EYEBROW = 'text-[10.5px] font-extrabold uppercase tracking-[0.08em] text-slate-400';

/** The small heading over a leg: "1 of 2" ("Journey" for one) — its route and date have their own lines. */
const legPosition = (index, count) => (count > 1 ? `${index + 1} of ${count}` : 'Journey');

function formatDay(iso) {
  if (!iso) return 'Date to be confirmed';
  return formatWeekdayDate(iso) || iso;
}

/** 'Impact level L6C; Eligible flight cabins: Not eligible; Eligible train classes: 3A, CC.' -> chips. */
const eligibilityParts = (text) =>
  (text || '')
    .split(';')
    .map((part) => part.trim().replace(/\.$/, '').replace('Eligible flight cabins:', 'Flights:').replace('Eligible train classes:', 'Trains:'))
    .filter(Boolean);

function Shell({ children }) {
  return (
    <div className="flex min-h-screen w-full items-start justify-center bg-slate-50 px-4 py-8 sm:py-12">
      {/* Above the app's floating-dots layer (ParticleBackground), so the dots stay behind the cards. */}
      <div className="relative z-10 w-full max-w-xl">
        <div className="mb-8 flex flex-col items-center gap-2">
          <img src="/assets/travora-si-logo.png" alt="Travora" className="h-16 w-auto object-contain sm:h-20" />
          <span className="text-[11px] font-bold uppercase tracking-[0.14em] text-slate-400">Ticket booking</span>
        </div>
        {children}
      </div>
    </div>
  );
}

// How often an open Messages tab checks for replies.
const THREAD_POLL_MS = 30000;

/** Above a leg's upload form: the ticket the company chose for it — the one to book. */
function ChosenTicket({ agreed }) {
  const o = agreed.option || {};
  const name = [o.name, o.number].filter(Boolean).join(' ') || optionParts(o).name;
  const kind = [o.travel_class, o.fare_type].filter(Boolean).join(' · ');
  const stations = [o.from_station, o.to_station].filter(Boolean).join(' → ');
  const nextDay = Boolean(o.depart_date && o.arrive_date && o.arrive_date > o.depart_date);
  return (
    <div className="overflow-hidden rounded-xl border border-emerald-200">
      <p className="flex flex-wrap items-center gap-x-2 bg-emerald-50 px-4 py-2 text-xs text-emerald-900">
        <CheckCircle2 size={14} className="text-emerald-600" />
        <b>Book this one</b>
        <span className="text-emerald-700">
          · {agreed.chosen_by} chose option {agreed.option_index + 1}
        </span>
      </p>
      <div className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-1 px-4 py-3 sm:grid-cols-[minmax(0,1fr)_minmax(0,1.2fr)_auto]">
        <div className="min-w-0">
          <p className="text-sm font-bold text-ink">{name}</p>
          {kind ? <p className="text-xs text-slate-500">{kind}</p> : null}
        </div>
        <div className="col-span-2 row-start-2 min-w-0 sm:col-span-1 sm:row-start-auto">
          <p className="text-sm font-bold tabular-nums text-ink">
            {o.depart_time || '—'} → {o.arrive_time || '—'}
            {nextDay ? <span className="ml-0.5 align-top text-[10px] font-bold text-amber-700">+1</span> : null}
            {o.depart_date ? <span className="ml-2 text-xs font-semibold text-slate-500">{formatDate(o.depart_date)}</span> : null}
          </p>
          {stations ? <p className="text-xs text-slate-500">{stations}</p> : null}
        </div>
        <p className="text-right text-base font-extrabold tabular-nums text-ink">{optionParts(o).fare || '—'}</p>
      </div>
    </div>
  );
}

/**
 * A leg the company hasn't chosen a ticket for yet: it can't be booked or uploaded until they do
 * (the server refuses it too — travel_request_service._assert_admin_chose).
 */
function WaitingForChoice({ seg, offered, onSendOptions }) {
  const last = offered[offered.length - 1];
  return (
    <div className="rounded-2xl border border-dashed border-slate-300 bg-white p-5">
      <div className="flex items-start gap-3">
        <span className="grid h-9 w-9 flex-none place-items-center rounded-full bg-slate-100 text-slate-500" aria-hidden="true">
          <Lock size={16} />
        </span>
        <div className="min-w-0 flex-1">
          <p className="flex items-center gap-1.5 text-[11px] font-bold text-slate-700">
            <ModeIcon mode={seg.mode} className="text-slate-400" />
            {seg.label}
          </p>
          <p className="mt-1 text-sm font-bold text-ink">
            {last ? 'Waiting for the company to choose' : 'Send the company options for this leg'}
          </p>
          <p className="mt-0.5 text-[13px] text-slate-500">
            {last
              ? `You sent ${last.options.length} ${last.options.length === 1 ? 'option' : 'options'} on ${formatDatetime(last.created_at)}. You can book and upload this ticket once they choose one — you’ll be emailed.`
              : 'You can book and upload this ticket once they choose one of your options.'}
          </p>
          <button
            type="button"
            onClick={onSendOptions}
            className="mt-3 inline-flex items-center gap-1.5 rounded-lg border border-brand/30 bg-white px-3 py-1.5 text-sm font-bold text-brand hover:bg-brand/5"
          >
            <Ticket size={14} /> {last ? 'Send more options' : 'Send options'}
          </button>
        </div>
      </div>
    </div>
  );
}

export default function AgentBookingPage() {
  const { token } = useParams();
  const [searchParams] = useSearchParams();
  const { showToast } = useToast();
  // The message emails link here with ?tab=messages.
  const [tab, setTab] = useState(searchParams.get('tab') === 'messages' ? 'messages' : 'upload');
  // On a phone the legs and details fold away under the traveller's name.
  const [showTrip, setShowTrip] = useState(false);
  const [thread, setThread] = useState(null); // {messages, admins_reachable}
  const [sending, setSending] = useState(false);
  // The options window: false, or {seq} — the leg it opens on (null: the first without options yet).
  const [offering, setOffering] = useState(false);
  const [state, setState] = useState('loading'); // 'loading' | 'ready' | 'invalid'
  const [trip, setTrip] = useState(null);
  const [uploadsBySeq, setUploadsBySeq] = useState({});
  const uploadsRef = useRef(uploadsBySeq);
  uploadsRef.current = uploadsBySeq;
  const [ticketReads, setTicketReads] = useState({});
  const [busySeq, setBusySeq] = useState(null);
  const [doneBanner, setDoneBanner] = useState(false);
  // The ticket change (cancel / reschedule) being saved.
  const [busyTask, setBusyTask] = useState(null);

  // `afterLastTask`: the link closes once a booked trip's last ticket change is done, so a 404 then
  // means "all done", not "no longer valid".
  async function loadTrip({ afterLastTask = false } = {}) {
    try {
      const { data } = await axios.get(`${PUBLIC_API_BASE}/${token}`);
      setTrip(data);
      setState('ready');
    } catch {
      if (afterLastTask) setDoneBanner(true);
      else setState('invalid');
    }
  }

  /** The new ticket of a rescheduled leg, read to fill in its details (the leg's read-ticket). */
  async function readTaskTicket(task, file) {
    const fd = new FormData();
    fd.append('file', file);
    fd.append('leg_sequence', String(task.leg_sequence));
    const { data } = await axios.post(`${PUBLIC_API_BASE}/${token}/read-ticket`, fd, {
      headers: { 'Content-Type': 'multipart/form-data' },
    });
    return { pnr: data.pnr, provider: data.provider, amount: data.amount, mismatch: data.mismatch };
  }

  async function submitTask(task, fields) {
    setBusyTask(task.id);
    try {
      const action = task.kind === CANCEL ? 'cancel' : 'reschedule';
      await axios.post(`${PUBLIC_API_BASE}/${token}/tasks/${task.id}/${action}`, taskFormData(task, fields), {
        headers: { 'Content-Type': 'multipart/form-data' },
      });
      showToast(task.kind === CANCEL ? 'Marked cancelled — the company has been told' : 'New ticket saved — the traveller has it', 'success');
      await loadTrip({ afterLastTask: (trip?.tasks || []).length <= 1 });
    } catch (err) {
      showToast(errorText(err, 'Couldn’t save this — try again'), 'error');
    } finally {
      setBusyTask(null);
    }
  }

  useEffect(() => {
    loadTrip();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token]);

  // How many of the company's choices ("Book this one") the page has seen: a new one unlocks a leg.
  const choicesSeen = useRef(null);
  const loadThread = useCallback(async () => {
    try {
      const { data } = await axios.get(`${PUBLIC_API_BASE}/${token}/messages`);
      setThread(data);
      const choices = data.messages.filter((m) => m.kind === 'CHOICE').length;
      if (choicesSeen.current !== null && choices !== choicesSeen.current) loadTrip();
      choicesSeen.current = choices;
    } catch {
      /* the trip itself says whether the link still works */
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- loadTrip only reads the token
  }, [token]);

  useEffect(() => {
    if (state !== 'ready') return undefined;
    loadThread();
    if (tab !== 'messages') return undefined;
    const timer = setInterval(() => {
      if (document.visibilityState === 'visible') loadThread();
    }, THREAD_POLL_MS);
    return () => clearInterval(timer);
  }, [state, tab, loadThread]);

  async function sendMessage(body, files) {
    const fd = new FormData();
    fd.append('body', body);
    files.forEach((f) => fd.append('files', f));
    setSending(true);
    try {
      const { data } = await axios.post(`${PUBLIC_API_BASE}/${token}/messages`, fd, { headers: { 'Content-Type': 'multipart/form-data' } });
      setThread(data);
      showToast('Sent — the company has been emailed', 'success');
    } catch (err) {
      showToast(errorText(err, 'Couldn’t send the message'), 'error');
      throw err;
    } finally {
      setSending(false);
    }
  }

  const closeOptions = useCallback(() => setOffering(false), []);

  /** Gemini reads pasted options (or a screenshot of them) the page couldn't read itself. */
  async function readOptions({ seq, text, file }) {
    const fd = new FormData();
    fd.append('leg_sequence', String(seq));
    if (text) fd.append('text', text);
    if (file) fd.append('file', file);
    const { data } = await axios.post(`${PUBLIC_API_BASE}/${token}/read-options`, fd, { headers: { 'Content-Type': 'multipart/form-data' } });
    return data.options;
  }

  /** An options spreadsheet (.xlsx / .csv), opened on the server: {rows, sheet, sheets}. */
  async function readSheet(file) {
    const fd = new FormData();
    fd.append('file', file);
    const { data } = await axios.post(`${PUBLIC_API_BASE}/${token}/read-sheet`, fd, { headers: { 'Content-Type': 'multipart/form-data' } });
    return data;
  }

  async function sendOptions(legSequence, options, body) {
    setSending(true);
    try {
      const { data } = await axios.post(`${PUBLIC_API_BASE}/${token}/options`, { leg_sequence: legSequence, options, body: body || null });
      setThread(data);
      setOffering(false);
      showToast('Options sent — you’ll be emailed which one they choose', 'success');
    } finally {
      // A refusal is shown in the options window itself, on the box to fix — no pop-up as well.
      setSending(false);
    }
  }

  function getUploadFields(seq) {
    return uploadsBySeq[seq] || EMPTY_UPLOAD_FIELDS;
  }
  // The other legs a ticket uploaded on `seq` can also go on: this link's legs still to book that
  // the company has chosen a ticket for (one ticket often covers a round trip).
  function otherLegsFor(seq) {
    return (trip?.segments || []).filter((s) => s.seq !== seq && !s.ticketed && !s.rescheduling && s.agreed);
  }
  function patchUploadFields(seq, patch) {
    setUploadsBySeq((prev) => ({ ...prev, [seq]: { ...(prev[seq] || EMPTY_UPLOAD_FIELDS), ...patch } }));
  }

  // Same auto-fill-from-file behaviour as the Travel Desk's own upload form (see TravelDeskPage's
  // onTicketFile — kept in step with it, just talking to the public read-ticket endpoint).
  async function onTicketFile(seq, file) {
    const before = ticketReads[seq];
    const fromLastFile = before?.status === 'done' ? before.values || {} : {};
    const lastRefused = before?.status === 'failed';
    const current = uploadsBySeq[seq] || EMPTY_UPLOAD_FIELDS;
    const cleared = {};
    for (const [field, value] of Object.entries(fromLastFile)) {
      if (value && current[field] === value) cleared[field] = '';
    }
    patchUploadFields(seq, { ...cleared, file });
    if (!file) {
      setTicketReads((prev) => ({ ...prev, [seq]: null }));
      return;
    }
    const replaceable = new Set(Object.keys(cleared));
    if (lastRefused) ['pnr_or_booking_ref', 'provider', 'ticket_amount'].forEach((f) => replaceable.add(f));
    const readToken = `${seq}-${Date.now()}`;
    setTicketReads((prev) => ({ ...prev, [seq]: { status: 'reading', token: readToken } }));
    const fd = new FormData();
    fd.append('file', file);
    fd.append('leg_sequence', String(seq));
    try {
      const { data } = await axios.post(`${PUBLIC_API_BASE}/${token}/read-ticket`, fd, {
        headers: { 'Content-Type': 'multipart/form-data' },
      });
      const latest = uploadsRef.current[seq] || EMPTY_UPLOAD_FIELDS;
      if (latest.file !== file) return;
      const values = {};
      for (const [field, value] of [
        ['pnr_or_booking_ref', data.pnr],
        ['provider', data.provider],
        ['ticket_amount', data.amount],
      ]) {
        if (value && (!latest[field].trim() || replaceable.has(field))) values[field] = value;
      }
      // The other legs this ticket covers, ticked with their fares (a new file's suggestion).
      const also = alsoFromRead(data.also_legs, otherLegsFor(seq));
      setUploadsBySeq((prev) =>
        (prev[seq] || EMPTY_UPLOAD_FIELDS).file !== file ? prev : { ...prev, [seq]: { ...prev[seq], ...values, also } },
      );
      setTicketReads((prev) =>
        prev[seq]?.token !== readToken
          ? prev
          : {
              ...prev,
              [seq]: data.pnr || data.provider || data.amount || data.mismatch
                ? { status: 'done', token: readToken, filled: Object.keys(values), values, mismatch: data.mismatch, fareSplit: data.fare_split }
                : { status: 'failed', token: readToken, message: 'Couldn’t read this ticket — type it in.' },
            },
      );
    } catch (err) {
      setTicketReads((prev) =>
        prev[seq]?.token !== readToken
          ? prev
          : { ...prev, [seq]: { status: 'failed', token: readToken, message: errorText(err, 'Couldn’t read this ticket — type it in.') } },
      );
    }
  }

  async function onUpload(e, seq) {
    e.preventDefault();
    const fields = getUploadFields(seq);
    if (!fields.file) {
      showToast('Choose a ticket file', 'error');
      return;
    }
    const fareMissing = fareProblem(fields);
    if (fareMissing) {
      showToast(`Enter ${fareMissing} in rupees`, 'error');
      return;
    }
    const fd = new FormData();
    fd.append('file', fields.file);
    fd.append('leg_sequence', String(seq));
    fd.append('pnr_or_booking_ref', fields.pnr_or_booking_ref || '');
    fd.append('provider', fields.provider || '');
    fd.append('ticket_amount', String(fields.ticket_amount));
    fd.append('notes_for_employee', fields.notes_for_employee || '');
    appendAlsoLegs(fd, fields);
    const done = [seq, ...alsoSeqs(fields)];
    setBusySeq(seq);
    try {
      const { data } = await axios.post(`${PUBLIC_API_BASE}/${token}/upload-ticket`, fd, {
        headers: { 'Content-Type': 'multipart/form-data' },
      });
      setUploadsBySeq((prev) => {
        const next = { ...prev };
        done.forEach((s) => delete next[s]);
        return next;
      });
      setTicketReads((prev) => ({ ...prev, ...Object.fromEntries(done.map((s) => [s, null])) }));
      showToast(done.length > 1 ? `Ticket uploaded for ${done.length} legs` : 'Ticket uploaded', 'success');
      // The last ticket books the whole trip, and a fully booked trip's link stops working — so
      // reloading through it now would show "no longer valid". Go straight to the thank-you screen.
      if (data?.status === 'BOOKED' && !(trip?.tasks || []).length) {
        setDoneBanner(true);
        return;
      }
      await loadTrip();
    } catch (err) {
      showToast(errorText(err, 'Upload failed'), 'error');
    } finally {
      setBusySeq(null);
    }
  }

  useEffect(() => {
    if (trip && !trip.booking_invalid && !trip.switched_to_self && !(trip.tasks || []).length && trip.segments?.every((s) => s.ticketed)) {
      setDoneBanner(true);
    }
  }, [trip]);

  if (state === 'loading') {
    return (
      <Shell>
        <div className="flex items-center justify-center gap-2 rounded-2xl border border-slate-200 bg-white p-10 text-sm font-semibold text-slate-500 shadow-sm">
          <Clock className="animate-spin text-slate-400" size={16} /> Loading…
        </div>
      </Shell>
    );
  }

  if (state === 'invalid') {
    return (
      <Shell>
        <div className="flex flex-col items-center gap-3 rounded-2xl border border-slate-200 bg-white p-10 text-center shadow-sm">
          <AlertTriangle className="text-amber-500" size={28} />
          <h1 className="text-base font-bold text-slate-800">This link is no longer valid</h1>
          <p className="max-w-sm text-sm text-slate-500">
            It may have already been used, replaced by a newer link, or the trip is no longer open for booking.
            Contact the Travel Desk if you think this is a mistake.
          </p>
        </div>
      </Shell>
    );
  }

  if (doneBanner) {
    return (
      <Shell>
        <div className="overflow-hidden rounded-2xl border border-emerald-200 bg-white text-center shadow-sm">
          <div className="flex flex-col items-center gap-3 bg-emerald-50 px-8 py-9">
            <span className="grid h-14 w-14 place-items-center rounded-full bg-emerald-100">
              <CheckCircle2 className="text-emerald-600" size={30} />
            </span>
            <h1 className="text-xl font-extrabold text-emerald-900">All tickets uploaded</h1>
            <p className="max-w-sm text-sm text-emerald-800/80">
              Thank you — {trip.reference} for {trip.employee_name} is fully booked, and the Travel Desk has been told.
            </p>
          </div>
          <ul className="divide-y divide-slate-100 px-6 py-2 text-left">
            {trip.segments.map((seg) => (
              <li key={seg.seq} className="flex items-center gap-2 py-3 text-sm">
                <CheckCircle2 size={15} className="flex-none text-emerald-600" />
                <span className="min-w-0 truncate font-semibold text-slate-700">
                  {seg.from_city} → {seg.to_city}
                </span>
                <span className="ml-auto flex-none text-xs text-slate-500">{formatDay(seg.travel_date)}</span>
              </li>
            ))}
          </ul>
          <p className="border-t border-slate-100 px-6 py-4 text-xs text-slate-500">You can close this page. This link is no longer needed.</p>
        </div>
      </Shell>
    );
  }

  // Changed to self booking by an IT admin: the page only says the booking for this traveller is
  // no longer valid; nothing can be uploaded or sent from it any more.
  if (trip.booking_invalid || trip.switched_to_self) {
    return (
      <Shell>
        <BookingInvalidNotice traveller={trip.employee_name} reference={trip.reference} notice={trip.notice} />
      </Shell>
    );
  }

  const total = trip.segments.length;
  const booked = trip.segments.filter((s) => s.ticketed);
  // A leg being rescheduled by a trip change gets its new ticket from "Changes to make".
  const rescheduling = trip.segments.filter((s) => s.rescheduling);
  const toBook = trip.segments.filter((s) => !s.ticketed && !s.rescheduling);

  const route = [trip.segments[0]?.from_city, ...trip.segments.map((s) => s.to_city)].filter((c, i, all) => c && c !== all[i - 1]).join(' → ');
  const firstDay = trip.segments[0]?.travel_date;
  const lastDay = trip.segments[trip.segments.length - 1]?.travel_date;
  const toDo = toBook.length + (trip.tasks || []).length;
  const tabs = [
    ['upload', Upload, 'Upload tickets', toDo],
    ['messages', MessageSquare, 'Messages', thread?.messages?.length || 0],
  ];

  return (
    <div className="relative z-10 flex min-h-screen flex-col bg-slate-50 text-ink lg:h-screen">
      <header className="flex flex-none flex-wrap items-center gap-x-4 gap-y-1.5 border-b border-slate-200 bg-white px-4 py-2.5 sm:px-6">
        <img src="/assets/travora-si-logo.png" alt="Travora" className="h-8 w-auto object-contain" />
        <span className="hidden h-6 w-px bg-slate-200 sm:block" aria-hidden="true" />
        <span className="rounded-full bg-brand/10 px-2.5 py-1 text-xs font-bold text-brand">
          {trip.reference}
          {AGENT_BOOKING_LABEL[trip.agent_mode] ? ` · ${AGENT_BOOKING_LABEL[trip.agent_mode]}` : ''}
        </span>
        <h1 className="text-[15px] font-bold">{trip.employee_name}</h1>
        <span className="hidden min-w-0 truncate text-sm text-slate-500 md:inline">
          {route}
          {firstDay ? ` · ${formatDay(firstDay)}` : ''}
          {lastDay && lastDay !== firstDay ? ` – ${formatDay(lastDay)}` : ''}
        </span>
        <span className="flex-1" />
        <span
          className={`rounded-full px-2.5 py-1 text-xs font-bold tabular-nums ${booked.length === total ? 'bg-emerald-100 text-emerald-800' : 'bg-amber-100 text-amber-800'}`}
        >
          {booked.length} of {total} booked
        </span>
      </header>

      <div className="flex min-h-0 flex-1 flex-col lg:flex-row">
        {/* Left: who to book for and the legs. Scrolls on its own beside the work. */}
        <aside aria-label="Trip details" className="flex-none border-b border-slate-200 bg-white lg:w-[360px] lg:overflow-y-auto lg:border-b-0 lg:border-r">
          <div className="space-y-5 p-4 sm:p-5">
            <section>
              <h2 className={EYEBROW}>Book in the name of</h2>
              <div className="mt-2 flex items-start justify-between gap-3">
                <div className="min-w-0">
                  <p className="break-words font-heading text-lg font-bold leading-tight text-ink">{trip.id_name || trip.employee_name}</p>
                  <p className="mt-0.5 text-xs text-slate-500">
                    {trip.id_name ? `As per ID${trip.id_type ? ` · ${trip.id_type}` : ''}` : 'Traveller'} · {TRIP_TYPE_LABEL[trip.trip_type] || trip.trip_type}
                  </p>
                </div>
                {trip.has_id_proof ? (
                  <a
                    href={`${PUBLIC_API_BASE}/${encodeURIComponent(token)}/id-proof`}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex flex-none items-center gap-1.5 rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs font-bold text-ink hover:bg-slate-50"
                  >
                    <IdCard size={14} /> View ID
                  </a>
                ) : null}
              </div>
              {trip.meal_preference || trip.passport_number ? (
                <dl className="mt-3 space-y-1.5 text-[13px]">
                  {trip.meal_preference ? (
                    <div className="flex justify-between gap-3">
                      <dt className="text-slate-500">Meal</dt>
                      <dd className="font-bold text-ink">{trip.meal_preference}</dd>
                    </div>
                  ) : null}
                  {trip.passport_number ? (
                    <div className="flex justify-between gap-3">
                      <dt className="text-slate-500">Passport{trip.passport_expiry ? ` · till ${formatDate(trip.passport_expiry)}` : ''}</dt>
                      <dd className="font-mono font-bold text-ink">{trip.passport_number}</dd>
                    </div>
                  ) : null}
                </dl>
              ) : null}
            </section>

            <button
              type="button"
              onClick={() => setShowTrip(!showTrip)}
              aria-expanded={showTrip}
              className="flex w-full items-center justify-between rounded-lg border border-slate-200 px-3 py-2 text-sm font-bold text-slate-700 lg:hidden"
            >
              Legs and details
              <ChevronDown size={16} className={`transition-transform ${showTrip ? 'rotate-180' : ''}`} />
            </button>
            <div className={`space-y-5 ${showTrip ? '' : 'hidden lg:block'}`}>
              <section>
                <h2 className={EYEBROW}>
                  {total} {total === 1 ? 'leg' : 'legs'}
                </h2>
                <ol className="mt-2.5 space-y-2.5">
                  {trip.segments.map((seg, segIndex) => (
                    <li key={seg.seq} className={`rounded-xl border p-3 ${seg.ticketed ? 'border-emerald-200 bg-emerald-50/50' : 'border-slate-200 bg-white'}`}>
                      <div className="flex items-center justify-between gap-2">
                        <span className="flex items-center gap-1.5 text-xs font-semibold text-slate-600">
                          <ModeIcon mode={seg.mode} className="text-slate-400" />
                          {MODE_LABEL[seg.mode] || seg.mode} · {legPosition(segIndex, total)}
                        </span>
                        {seg.rescheduling ? (
                          <span className="rounded-full bg-amber-100 px-2 py-0.5 text-[11px] font-bold text-amber-800">Rescheduling</span>
                        ) : seg.ticketed ? (
                          <span className="inline-flex items-center gap-1 rounded-full bg-emerald-100 px-2 py-0.5 text-[11px] font-bold text-emerald-700">
                            <CheckCircle2 size={11} /> Booked
                          </span>
                        ) : (
                          <span className="rounded-full bg-amber-100 px-2 py-0.5 text-[11px] font-bold text-amber-800">To book</span>
                        )}
                      </div>
                      <p className="mt-1.5 font-heading text-base font-bold text-ink">
                        {seg.from_city} → {seg.to_city}
                      </p>
                      <p className="mt-0.5 flex items-center gap-1.5 text-[13px] text-slate-600">
                        <CalendarDays size={13} className="text-slate-400" /> {formatDay(seg.travel_date)}
                      </p>
                      {seg.pick && !seg.ticketed ? (
                        <div className="mt-2.5">
                          <TravelerPick pick={seg.pick} />
                        </div>
                      ) : null}
                    </li>
                  ))}
                </ol>
              </section>
              {trip.notes ? (
                <section>
                  <h2 className={EYEBROW}>Notes from the traveller</h2>
                  <p className="mt-2 rounded-lg bg-slate-50 px-3 py-2.5 text-sm text-slate-700">“{trip.notes}”</p>
                </section>
              ) : null}
              {trip.entitlement_text ? (
                <section>
                  <h2 className={EYEBROW}>Eligible for</h2>
                  <div className="mt-2 flex flex-wrap gap-1.5">
                    {eligibilityParts(trip.entitlement_text).map((part) => (
                      <span key={part} className="rounded-full bg-slate-100 px-2.5 py-1 text-xs font-semibold text-slate-700">
                        {part}
                      </span>
                    ))}
                  </div>
                </section>
              ) : null}
              <TripChanges changes={trip.changes} />
            </div>
            <p className="flex items-start gap-1.5 text-xs leading-relaxed text-slate-500">
              <ShieldCheck size={13} className="mt-0.5 flex-none" />
              This link is only for this trip and needs no login. If the Travel Desk sends a new one, this one stops working.
            </p>
          </div>
        </aside>

        <main className="flex min-h-0 min-w-0 flex-1 flex-col">
          {/* Right: uploading tickets, or talking to the company about which to book. */}
          <div className="flex flex-none flex-wrap items-center gap-x-4 border-b border-slate-200 bg-white px-4 sm:px-6">
            <div role="tablist" aria-label="Booking" className="flex gap-1">
              {tabs.map(([key, Icon, label, count]) => (
                <button
                  key={key}
                  type="button"
                  role="tab"
                  aria-selected={tab === key}
                  onClick={() => {
                    setTab(key);
                    if (key === 'upload') loadTrip(); // the company may have chosen a ticket since
                  }}
                  className={`-mb-px flex items-center gap-2 border-b-2 px-3 py-3.5 text-sm font-bold transition-colors ${
                    tab === key ? 'border-brand text-brand' : 'border-transparent text-slate-500 hover:text-ink'
                  }`}
                >
                  <Icon size={15} /> {label}
                  {count ? (
                    <span className={`rounded-full px-1.5 text-[11px] tabular-nums ${tab === key ? 'bg-brand text-white' : 'bg-slate-100 text-slate-600'}`}>{count}</span>
                  ) : null}
                </button>
              ))}
            </div>
            <span className="flex-1" />
            <span className="hidden py-2 text-xs text-slate-500 xl:inline">
              {tab === 'messages'
                ? 'Send options; book a leg once the company chooses one. Each message is emailed.'
                : 'Book the ticket the company chose, then upload it here.'}
            </span>
          </div>

          {tab === 'messages' ? (
            <ChatPane
              className="h-[calc(100dvh-110px)] min-h-[480px] lg:h-auto lg:flex-1"
              count={thread?.messages?.length || 0}
              notice={
                thread && !thread.admins_reachable ? (
                  <p className="flex-none border-b border-amber-200 bg-amber-50 px-4 py-2.5 text-xs font-semibold text-amber-800 sm:px-6">
                    Nobody at the company is set up to get these messages yet — contact the Travel Desk directly.
                  </p>
                ) : null
              }
              footer={
                <MessageComposer
                  onSend={sendMessage}
                  busy={sending}
                  placeholder="Write to the company…"
                  actions={
                    toBook.length ? (
                      <button
                        type="button"
                        onClick={() =>
                          setOffering({
                            seq: toBook.find((seg) => !(thread?.messages || []).some((m) => m.kind === 'OPTIONS' && m.leg_sequence === seg.seq))?.seq ?? null,
                          })
                        }
                        className="inline-flex h-11 flex-none items-center gap-1.5 rounded-xl border border-brand/30 bg-white px-3 text-sm font-bold text-brand hover:bg-brand/5"
                      >
                        <Ticket size={15} /> <span className="hidden sm:inline">Send options</span>
                      </button>
                    ) : null
                  }
                />
              }
            >
              <MessageThread
                messages={thread?.messages || []}
                fileUrl={(id) => `${PUBLIC_API_BASE}/${encodeURIComponent(token)}/messages/files/${id}`}
                travellerName={trip.employee_name?.split(' ')[0]}
                emptyText={toBook.length ? 'No messages yet. Use Send options to offer the company tickets to choose from.' : 'No messages yet.'}
              />
              {offering ? (
                <OptionsComposer
                  legs={toBook.map((seg) => ({
                    seq: seg.seq,
                    heading: legHeading(trip.trip_type, seg.seq, seg.from_city, seg.to_city),
                    from_city: seg.from_city,
                    to_city: seg.to_city,
                    travel_date: seg.travel_date,
                    mode: seg.mode,
                  }))}
                  initialSeq={offering.seq}
                  onSend={sendOptions}
                  onRead={readOptions}
                  onReadSheet={readSheet}
                  onCancel={closeOptions}
                  busy={sending}
                />
              ) : null}
            </ChatPane>
          ) : (
            <div className="min-h-0 flex-1 overflow-y-auto px-4 py-5 sm:px-6">
              <section aria-label="Upload tickets" className="mx-auto max-w-3xl space-y-3">
                <TicketTasksSection
                  tasks={trip.tasks || []}
                  title="Changes to make"
                  intro="The trip was changed and approved. Cancel or reschedule these tickets, and enter the charges (0 if there were none)."
                  solid
                  onRead={readTaskTicket}
                  onSubmit={submitTask}
                  busyId={busyTask}
                  className="mb-2"
                />
                {toBook.length ? (
                  <p className="text-sm text-slate-500">
                    <b className="text-ink">
                      {toBook.length} {toBook.length === 1 ? 'leg' : 'legs'} to book.
                    </b>
                    {toBook.some((seg) => seg.agreed) ? ' Choosing the ticket file fills in what it can read — check it before saving.' : ' Send the company options for each; you can upload once they choose one.'}
                  </p>
                ) : null}

                {rescheduling.map((seg) => (
                  <div key={seg.seq} className="flex items-center gap-2 rounded-xl border border-amber-200 bg-amber-50/60 px-4 py-3 text-sm">
                    <Clock size={16} className="flex-none text-amber-600" />
                    <span className="min-w-0 truncate font-semibold text-slate-700">{seg.label}</span>
                    <span className="ml-auto flex-none text-xs font-bold text-amber-800">Being rescheduled — see Changes to make</span>
                  </div>
                ))}
                {booked.map((seg) => (
                  <div key={seg.seq} className="flex items-center gap-2 rounded-xl border border-emerald-200 bg-emerald-50/50 px-4 py-3 text-sm">
                    <CheckCircle2 size={16} className="flex-none text-emerald-600" />
                    <span className="min-w-0 truncate font-semibold text-slate-700">{seg.label}</span>
                    <span className="ml-auto flex-none text-xs font-bold text-emerald-700">Ticket uploaded</span>
                  </div>
                ))}

                {toBook.map((seg) =>
                  toBook.some((o) => o.seq !== seg.seq && seg.seq in (uploadsBySeq[o.seq]?.also || {})) ? (
                    // Ticked on another leg's form: it goes on that ticket.
                    <div key={seg.seq} className="flex items-center gap-2 rounded-xl border border-brand/20 bg-brand/5 px-4 py-3 text-sm">
                      <Ticket size={16} className="flex-none text-brand" />
                      <span className="min-w-0 truncate font-semibold text-slate-700">{seg.label}</span>
                      <span className="ml-auto flex-none text-xs font-bold text-brand">
                        On the same ticket as {toBook.find((o) => o.seq !== seg.seq && seg.seq in (uploadsBySeq[o.seq]?.also || {})).label}
                      </span>
                    </div>
                  ) : seg.agreed ? (
                    <SegmentUploadForm
                      key={seg.seq}
                      seg={seg}
                      pick={null}
                      note={<ChosenTicket agreed={seg.agreed} />}
                      fields={getUploadFields(seg.seq)}
                      onChange={(patch) => patchUploadFields(seg.seq, patch)}
                      onFile={(file) => onTicketFile(seg.seq, file)}
                      read={ticketReads[seg.seq]}
                      onSubmit={(e) => onUpload(e, seg.seq)}
                      busy={busySeq === seg.seq}
                      isOnlySegment={total === 1}
                      otherLegs={otherLegsFor(seg.seq)}
                      solid
                    />
                  ) : (
                    <WaitingForChoice
                      key={seg.seq}
                      seg={seg}
                      offered={(thread?.messages || []).filter((m) => m.kind === 'OPTIONS' && m.leg_sequence === seg.seq)}
                      onSendOptions={() => {
                        setTab('messages');
                        setOffering({ seq: seg.seq });
                      }}
                    />
                  ),
                )}
              </section>
            </div>
          )}
        </main>
      </div>
    </div>
  );
}
