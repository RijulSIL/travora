import axios from 'axios';
import { AlertTriangle, CalendarDays, CheckCircle2, ChevronDown, Clock, CornerDownRight, Lock, ShieldCheck, UserRound, X } from 'lucide-react';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useParams, useSearchParams } from 'react-router-dom';

import { ChatPane, MessageComposer, MessageThread, PUBLIC_API, errorText, initials, optionParts } from '../../components/agentChat/Conversation';
import { awaitingChoice } from '../../components/agentChat/chatHelpers';
import { ModeIcon, TravelerPick } from '../../components/travel/SegmentUploadForm';
import { TripChanges, TripSwitchedNotice } from '../../components/travel/TripChanges';
import useToast from '../../hooks/useToast';
import { formatDatetime, formatWeekdayDate } from '../../utils/formatters';

/**
 * An admin's private page to talk to the travel agents about one trip: /agent-messages/:token.
 * No sign-in — the emailed link is the only credential, and it's this admin's alone (backend:
 * public_agent_messages.py / agent_conversation_service). One conversation per agent (flight,
 * train); the agent can offer ticket options, and choosing one tells them which to book.
 * Only the admins and the agent see these conversations.
 *
 * Laid out as a chat: a slim bar with the trip, the agents and the trip's legs on the left, and
 * the conversation on the right with the message box pinned under it.
 *
 * "Ask <traveller>" on an agent's message sends that one message to the traveller, who sees it in
 * Travora and can reply (traveller_share_service). Their reply shows here, to admins only; "Send
 * to agent" puts it in the message box to edit and send on.
 */
const API = `${PUBLIC_API}/agent-messages`;
const POLL_MS = 30000;
const TRIP_TYPE_LABEL = { ONE_WAY: 'One way', ROUND_TRIP: 'Round trip', MULTI_CITY: 'Multi-city' };
const MODE_LABEL = { TRAIN: 'Train', FLIGHT: 'Flight', BUS: 'Bus' };
const BOOKER = { FLIGHT: 'Flight agent', TRAIN: 'Train agent' };
const EYEBROW = 'text-[11px] font-extrabold uppercase tracking-[0.08em] text-slate-500';

const legPosition = (index, count) => (count > 1 ? `${index + 1} of ${count}` : 'Journey');
const MAX_NOTE = 1000;
const firstName = (name) => String(name || '').trim().split(/\s+/)[0] || 'the traveller';

/**
 * What "Send to agent" puts in the message box for the traveller's reply: a line saying which option
 * they'd prefer, then their words. The option itself goes with the message as a ticket (the server
 * adds it from the reply), laid out as the agent sent it.
 */
function replyForAgent(reply, name) {
  const lines = [];
  if (reply.option) {
    lines.push(`${name} would prefer option ${reply.option_index + 1}, shown below.`);
  }
  if (reply.body) lines.push(reply.body);
  return lines.join('\n\n');
}

/**
 * Under each of the agent's messages, admins only: "Ask <traveller>" (with an optional note) — also
 * opened by "Ask … first" on a list of options (`open` / `onOpenChange`); once sent, whether the
 * traveller has replied, their reply (only admins see it), and "Send to agent" to pass it on
 * through the message box.
 */
function TravellerShare({ message, travellerName, viewerName, canForward, forwarding, onShare, onForward, open, onOpenChange }) {
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const share = message.share;
  const first = firstName(travellerName);
  const who = (name) => (name === viewerName ? 'you' : name);
  const options = message.kind === 'OPTIONS';

  if (!share && !message.can_share) return null;

  if (!share) {
    if (!open) {
      // A list of options has its own "Ask … first" button in its bar.
      if (options) return null;
      return (
        <button
          type="button"
          onClick={() => onOpenChange(true)}
          className="inline-flex items-center gap-1 rounded-md px-1 py-0.5 text-xs font-bold text-brand hover:bg-brand/5"
        >
          <UserRound size={12} /> Ask {first}
        </button>
      );
    }
    const send = async (e) => {
      e.preventDefault();
      setBusy(true);
      setError('');
      try {
        await onShare(message.id, note.trim());
        onOpenChange(false);
      } catch (err) {
        setError(errorText(err, 'Couldn’t send it. Try again.'));
      } finally {
        setBusy(false);
      }
    };
    return (
      <form onSubmit={send} className="mt-1 rounded-xl border border-slate-200 bg-white p-3.5 shadow-sm">
        <p className="text-sm font-bold text-ink">Ask {travellerName} about this {options ? 'list' : 'message'}?</p>
        <p className="mt-0.5 text-xs leading-relaxed text-slate-500">
          They get an email and see it in Travora{options ? ', where they can pick the one they’d prefer' : ''}. Nothing else from here goes to them, and only admins see their reply.
        </p>
        <label className="mt-2.5 block">
          <span className="text-xs font-semibold text-slate-600">Note for {first} (optional)</span>
          <textarea
            value={note}
            maxLength={MAX_NOTE}
            onChange={(e) => setNote(e.target.value)}
            rows={2}
            autoFocus
            placeholder={options ? 'e.g. Please tell us which suits you by 5 pm today.' : 'e.g. Is this OK for you?'}
            className="mt-1 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-ink placeholder:text-slate-400 focus:border-brand focus:outline-none focus:ring-2 focus:ring-brand/20"
          />
        </label>
        {error ? <p className="mt-1.5 text-xs font-semibold text-red-600">{error}</p> : null}
        <div className="mt-2 flex justify-end gap-2">
          <button
            type="button"
            onClick={() => {
              onOpenChange(false);
              setError('');
            }}
            disabled={busy}
            className="rounded-lg px-3 py-1.5 text-xs font-bold text-slate-600 hover:bg-slate-100"
          >
            Cancel
          </button>
          <button type="submit" disabled={busy} className="inline-flex items-center gap-1.5 rounded-lg bg-brand px-3 py-1.5 text-xs font-bold text-white hover:bg-brand/90 disabled:opacity-50">
            <UserRound size={13} /> {busy ? 'Sending…' : `Send to ${first}`}
          </button>
        </div>
      </form>
    );
  }

  const reply = share.reply;
  const picked = reply?.option ? optionParts(reply.option) : null;
  return (
    <div className="mt-1 space-y-1.5">
      {!reply ? (
        <p className="flex flex-wrap items-center gap-x-1.5 px-1 text-xs text-slate-500">
          <UserRound size={12} className="text-slate-400" />
          Sent to {first} by {who(share.shared_by)} · {formatDatetime(share.shared_at)}
          <span className={`rounded-full px-2 py-px text-[11px] font-bold ${share.open ? 'bg-amber-100 text-amber-800' : 'bg-slate-100 text-slate-500'}`}>
            {share.open ? `Waiting for ${first}’s reply` : 'No reply — booked or chosen before they answered'}
          </span>
        </p>
      ) : (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 rounded-xl bg-sky-50 px-3.5 py-2.5 ring-1 ring-sky-100">
          <span className="min-w-0 flex-1 text-[13px] leading-relaxed text-sky-950">
            <b>{first} replied</b>
            {picked ? (
              <>
                {' '}
                · prefers option {reply.option_index + 1}, <b>{picked.name}</b>
                {picked.fare ? ` · ${picked.fare}` : ''}
              </>
            ) : null}
            {reply.body ? <span className="block whitespace-pre-wrap break-words text-slate-700">“{reply.body}”</span> : null}
            <span className="block text-[11px] text-sky-700">
              Only admins see this · {formatDatetime(reply.replied_at)}
              {share.note ? ` · your note: “${share.note}”` : ''}
            </span>
          </span>
          {share.forwarded ? (
            <span className="inline-flex items-center gap-1 text-xs font-semibold text-sky-800">
              <CheckCircle2 size={13} /> Sent to the agent by {who(share.forwarded.by)}
            </span>
          ) : canForward ? (
            <button
              type="button"
              onClick={() => onForward(share, replyForAgent(reply, first))}
              disabled={forwarding}
              className="inline-flex items-center gap-1.5 rounded-lg border border-sky-300 bg-white px-2.5 py-1.5 text-xs font-bold text-sky-800 hover:bg-sky-100 disabled:opacity-50"
            >
              <CornerDownRight size={13} /> {forwarding ? 'In the message box' : 'Send to agent'}
            </button>
          ) : null}
        </div>
      )}
    </div>
  );
}

/** 'Impact level L4B; Eligible flight cabins: Economy; ...' -> chips, as on the agent's page. */
const eligibilityParts = (text) =>
  (text || '')
    .split(';')
    .map((part) => part.trim().replace(/\.$/, '').replace('Eligible flight cabins:', 'Flights:').replace('Eligible train classes:', 'Trains:'))
    .filter(Boolean);

const LOGO = <img src="/assets/travora-si-logo.png" alt="Travora" className="h-8 w-auto object-contain" />;

/** Loading, or a link that no longer works: the logo over one card. */
function Notice({ children }) {
  return (
    <div className="relative z-10 flex min-h-screen w-full flex-col items-center bg-slate-50 px-4 py-10">
      <img src="/assets/travora-si-logo.png" alt="Travora" className="mb-8 h-14 w-auto object-contain" />
      <div className="w-full max-w-xl">{children}</div>
    </div>
  );
}

/** The trip's legs, the traveller's notes and what they're eligible for — the left panel. */
function TripDetails({ data, segments }) {
  return (
    <div className="space-y-5">
      <section>
        <h2 className={EYEBROW}>
          Trip · {TRIP_TYPE_LABEL[data.trip_type] || data.trip_type}
        </h2>
        <ol className="mt-2.5 space-y-2.5">
          {segments.map((seg, i) => (
            <li key={seg.seq} className={`rounded-xl border p-3 ${seg.ticketed ? 'border-emerald-200 bg-emerald-50/50' : 'border-slate-200 bg-white'}`}>
              <div className="flex items-center justify-between gap-2">
                <span className="flex items-center gap-1.5 text-xs font-semibold text-slate-600">
                  <ModeIcon mode={seg.mode} className="text-slate-400" />
                  {MODE_LABEL[seg.mode] || seg.mode} · {legPosition(i, segments.length)}
                </span>
                {seg.ticketed ? (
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
                <CalendarDays size={13} className="text-slate-400" /> {formatWeekdayDate(seg.travel_date) || 'Date to be confirmed'}
              </p>
              <p className="mt-0.5 text-xs text-slate-500">
                {seg.booked_by === 'SELF'
                  ? 'Booked by the traveller'
                  : `Booked by the ${seg.booked_by === 'DESK' ? 'Travel Desk' : (BOOKER[seg.mode] || 'travel agent').toLowerCase()}`}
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
      {data.notes ? (
        <section>
          <h2 className={EYEBROW}>Notes from {firstName(data.employee_name)}</h2>
          <p className="mt-2 rounded-lg bg-slate-50 px-3 py-2.5 text-sm text-slate-700">“{data.notes}”</p>
        </section>
      ) : null}
      {data.entitlement_text ? (
        <section>
          <h2 className={EYEBROW}>Eligible for</h2>
          <div className="mt-2 flex flex-wrap gap-1.5">
            {eligibilityParts(data.entitlement_text).map((part) => (
              <span key={part} className="rounded-full bg-slate-100 px-2.5 py-1 text-xs font-semibold text-slate-700">
                {part}
              </span>
            ))}
          </div>
        </section>
      ) : null}
      <TripChanges changes={data.changes} />
    </div>
  );
}

export default function AdminConversationPage() {
  const { token } = useParams();
  const [searchParams] = useSearchParams();
  const { showToast } = useToast();
  const [state, setState] = useState('loading'); // 'loading' | 'ready' | 'invalid'
  const [data, setData] = useState(null);
  const [mode, setMode] = useState((searchParams.get('agent') || '').toUpperCase() || null);
  const [sending, setSending] = useState(false);
  const [choosingKey, setChoosingKey] = useState(null);
  // "Send to agent" on the traveller's reply: the share it passes on, and the text handed to the box.
  const [forward, setForward] = useState(null); // {shareId, mode}
  const [prefill, setPrefill] = useState(null); // {key, text}
  // The message whose "Ask <traveller>" form is open.
  const [asking, setAsking] = useState(null);
  // On a phone the trip's details fold away above the chat.
  const [showTrip, setShowTrip] = useState(false);

  const load = useCallback(async () => {
    try {
      const { data: next } = await axios.get(`${API}/${token}`);
      setData(next);
      setState('ready');
    } catch {
      setState('invalid');
    }
  }, [token]);

  useEffect(() => {
    load();
    const timer = setInterval(() => {
      if (document.visibilityState === 'visible') load();
    }, POLL_MS);
    return () => clearInterval(timer);
  }, [load]);

  const conversations = data?.conversations || [];
  const current = conversations.find((c) => c.mode === mode) || conversations[0] || null;
  const bookedLegs = useMemo(() => new Set((data?.segments || []).filter((s) => s.ticketed).map((s) => s.seq)), [data]);

  const passingOn = forward && forward.mode === current?.mode ? forward : null;

  async function sendMessage(body, files) {
    const fd = new FormData();
    fd.append('mode', current.mode);
    fd.append('body', body);
    files.forEach((f) => fd.append('files', f));
    if (passingOn) fd.append('from_share_id', String(passingOn.shareId));
    setSending(true);
    try {
      const { data: next } = await axios.post(`${API}/${token}/messages`, fd, { headers: { 'Content-Type': 'multipart/form-data' } });
      setData(next);
      setForward(null);
      showToast(`Sent — the ${current.title.toLowerCase()} has been emailed`, 'success');
    } catch (err) {
      showToast(errorText(err, 'Couldn’t send the message'), 'error');
      throw err;
    } finally {
      setSending(false);
    }
  }

  async function shareWithTraveller(messageId, note) {
    const { data: next } = await axios.post(`${API}/${token}/share`, { message_id: messageId, note: note || null });
    setData(next);
    showToast(`Sent to ${next.employee_name} — they’ve been emailed`, 'success');
  }

  function passOn(share, text) {
    setForward({ shareId: share.id, mode: current.mode, withOption: Boolean(share.reply?.option) });
    setPrefill({ key: Date.now(), text });
  }

  function stopPassingOn() {
    setForward(null);
    setPrefill({ key: Date.now(), text: '' });
  }

  async function choose(messageId, optionIndex) {
    setChoosingKey(`${messageId}:${optionIndex}`);
    try {
      const { data: next } = await axios.post(`${API}/${token}/choose`, { message_id: messageId, option_index: optionIndex });
      setData(next);
      showToast(`Sent — the ${current.title.toLowerCase()} will book option ${optionIndex + 1}`, 'success');
    } catch (err) {
      showToast(errorText(err, 'Couldn’t send your choice'), 'error');
    } finally {
      setChoosingKey(null);
    }
  }

  if (state === 'loading') {
    return (
      <Notice>
        <div className="flex items-center justify-center gap-2 rounded-2xl border border-slate-200 bg-white p-10 text-sm font-semibold text-slate-500 shadow-sm">
          <Clock className="animate-spin text-slate-400" size={16} /> Loading…
        </div>
      </Notice>
    );
  }

  if (state === 'invalid') {
    return (
      <Notice>
        <div className="flex flex-col items-center gap-3 rounded-2xl border border-slate-200 bg-white p-10 text-center shadow-sm">
          <AlertTriangle className="text-amber-500" size={28} />
          <h1 className="text-base font-bold text-slate-800">This link is no longer valid</h1>
          <p className="max-w-sm text-sm text-slate-500">
            The trip may have been cancelled, or this link may belong to someone who’s no longer an admin.
          </p>
        </div>
      </Notice>
    );
  }

  const segments = data.segments;
  const booked = segments.filter((s) => s.ticketed).length;
  const first = segments[0];
  const last = segments[segments.length - 1];
  const route = first ? [first.from_city, ...segments.map((s) => s.to_city)].filter((c, i, all) => c && c !== all[i - 1]).join(' → ') : '';
  const traveller = firstName(data.employee_name);
  const closedText = data.switched_to_self
    ? 'This trip has been changed to self booking, so the conversation is closed.'
    : current?.link_cancelled
      ? `The ${current.title.toLowerCase()}'s booking link was cancelled when this trip was changed to self booking. Once the Travel Desk sends it to them again, you can write here.`
      : data.open
        ? 'This agent no longer has this trip, so the conversation is closed.'
        : 'Every ticket is booked, so this conversation is closed.';

  return (
    <div className="relative z-10 flex min-h-screen flex-col bg-slate-50 text-ink lg:h-screen">
      <header className="flex flex-none flex-wrap items-center gap-x-4 gap-y-1.5 border-b border-slate-200 bg-white px-4 py-2.5 sm:px-6">
        {LOGO}
        <span className="hidden h-6 w-px bg-slate-200 sm:block" aria-hidden="true" />
        <span className="rounded-full bg-brand/10 px-2.5 py-1 text-xs font-bold text-brand">{data.reference}</span>
        <h1 className="text-[15px] font-bold">{data.employee_name}</h1>
        <span className="hidden min-w-0 truncate text-sm text-slate-500 md:inline">
          {route}
          {first?.travel_date ? ` · ${formatWeekdayDate(first.travel_date)}` : ''}
          {last && last !== first && last.travel_date && last.travel_date !== first.travel_date ? ` – ${formatWeekdayDate(last.travel_date)}` : ''}
        </span>
        <span className="flex-1" />
        <span
          className={`rounded-full px-2.5 py-1 text-xs font-bold tabular-nums ${booked === segments.length ? 'bg-emerald-100 text-emerald-800' : 'bg-amber-100 text-amber-800'}`}
        >
          {booked === segments.length ? 'All booked' : `${booked} of ${segments.length} booked`}
        </span>
      </header>

      <div className="flex min-h-0 flex-1 flex-col lg:flex-row">
        <aside aria-label="Agents and trip" className="flex-none border-b border-slate-200 bg-white lg:w-[340px] lg:overflow-y-auto lg:border-b-0 lg:border-r">
          <div className="space-y-5 p-4 sm:p-5">
            {data.switched_to_self ? <TripSwitchedNotice notice={data.notice} switchedAt={data.switched_at} /> : null}
            {conversations.length ? (
              <section>
                <h2 className={EYEBROW}>Agents</h2>
                <div role="tablist" aria-label="Agents" className="mt-2 flex gap-1.5 lg:flex-col">
                  {conversations.map((c) => {
                    const active = current?.mode === c.mode;
                    const waiting = c.can_post && awaitingChoice(c.messages, bookedLegs);
                    return (
                      <button
                        key={c.mode}
                        type="button"
                        role="tab"
                        aria-selected={active}
                        onClick={() => {
                          setMode(c.mode);
                          setAsking(null);
                          if (forward && forward.mode !== c.mode) stopPassingOn();
                        }}
                        className={`flex min-w-0 flex-1 items-center gap-2.5 rounded-xl px-3 py-2.5 text-left transition-colors ${active ? 'bg-brand/10' : 'hover:bg-slate-50'}`}
                      >
                        <span
                          className={`grid h-9 w-9 flex-none place-items-center rounded-full text-xs font-extrabold ${active ? 'bg-brand text-white' : 'bg-slate-100 text-slate-600'}`}
                          aria-hidden="true"
                        >
                          {initials(c.title)}
                        </span>
                        <span className="min-w-0 flex-1">
                          <span className="block text-sm font-bold text-ink">{c.title}</span>
                          <span className={`block truncate text-xs ${waiting ? 'font-semibold text-amber-700' : 'text-slate-500'}`}>
                            {waiting ? 'Waiting for your choice' : c.messages.length ? `${c.messages.length} ${c.messages.length === 1 ? 'message' : 'messages'}` : 'No messages yet'}
                          </span>
                        </span>
                      </button>
                    );
                  })}
                </div>
              </section>
            ) : null}

            <button
              type="button"
              onClick={() => setShowTrip(!showTrip)}
              aria-expanded={showTrip}
              className="flex w-full items-center justify-between rounded-lg border border-slate-200 px-3 py-2 text-sm font-bold text-slate-700 lg:hidden"
            >
              Trip details
              <ChevronDown size={16} className={`transition-transform ${showTrip ? 'rotate-180' : ''}`} />
            </button>
            <div className={showTrip ? '' : 'hidden lg:block'}>
              <TripDetails data={data} segments={segments} />
            </div>

            <p className="flex items-start gap-1.5 text-xs leading-relaxed text-slate-500">
              <ShieldCheck size={13} className="mt-0.5 flex-none" />
              Your private link ({data.viewer_name}) — no sign-in, so don’t forward it. Only admins and the agent see these messages.
            </p>
          </div>
        </aside>

        <main className="flex min-h-0 min-w-0 flex-1 flex-col">
          {!current ? (
            <div className="grid flex-1 place-items-center p-8">
              <p className="max-w-sm text-center text-sm text-slate-500">No travel agent has this trip — the Travel Desk is booking it.</p>
            </div>
          ) : (
            <ChatPane
              className="h-[calc(100dvh-57px)] min-h-[480px] lg:h-auto lg:flex-1"
              count={current.messages.length}
              header={
                <>
                  <h2 className="text-[15px] font-bold text-ink">{current.title}</h2>
                  {current.agent_email ? <span className="min-w-0 truncate text-[13px] text-slate-500">{current.agent_email}</span> : null}
                  <span className="flex-1" />
                  {current.can_post ? (
                    <span className="hidden text-xs text-slate-500 xl:inline">The agent books a leg once one of you chooses its ticket. They’re emailed each message.</span>
                  ) : null}
                </>
              }
              footer={
                current.can_post ? (
                  <MessageComposer
                    onSend={sendMessage}
                    busy={sending}
                    placeholder={`Write to the ${current.title.toLowerCase()}…`}
                    prefill={prefill}
                    banner={
                      passingOn ? (
                        <div className="mb-2 flex items-center justify-between gap-3 rounded-lg bg-sky-50 px-3 py-2 text-xs text-sky-900">
                          <span className="flex items-center gap-1.5 font-semibold">
                            <CornerDownRight size={13} className="flex-none" />
                            Passing on {traveller}’s reply — edit it if you need to. The agent sees it marked as the traveller’s reply
                            {passingOn.withOption ? ', with the option they picked as a ticket.' : '.'}
                          </span>
                          <button
                            type="button"
                            onClick={stopPassingOn}
                            className="inline-flex flex-none items-center gap-1 rounded-md px-1.5 py-1 font-bold text-sky-800 hover:bg-sky-100"
                          >
                            <X size={12} /> Don’t pass it on
                          </button>
                        </div>
                      ) : null
                    }
                  />
                ) : (
                  <p className="flex items-center gap-2 px-4 py-4 text-sm text-slate-500 sm:px-6">
                    <Lock size={14} className="flex-none" />
                    {closedText}
                  </p>
                )
              }
            >
              <MessageThread
                messages={current.messages}
                fileUrl={(id) => `${API}/${encodeURIComponent(token)}/files/${id}`}
                onChoose={choose}
                canChoose={current.can_post}
                bookedLegs={bookedLegs}
                choosingKey={choosingKey}
                travellerName={traveller}
                onAsk={(id) => setAsking(id)}
                emptyText={`No messages yet. The ${current.title.toLowerCase()} sends ticket options here, and books a leg only once you choose one.`}
                renderBelow={(m) =>
                  m.sender === 'AGENT' ? (
                    <TravellerShare
                      message={m}
                      travellerName={data.employee_name}
                      viewerName={data.viewer_name}
                      canForward={current.can_post}
                      forwarding={passingOn?.shareId === m.share?.id}
                      onShare={shareWithTraveller}
                      onForward={passOn}
                      open={asking === m.id}
                      onOpenChange={(open) => setAsking(open ? m.id : null)}
                    />
                  ) : null
                }
              />
            </ChatPane>
          )}
        </main>
      </div>
    </div>
  );
}
