import axios from 'axios';
import {
  AlertTriangle,
  ArrowRight,
  CalendarDays,
  CheckCircle2,
  Clock,
  CornerDownRight,
  Lock,
  MessageSquare,
  ShieldCheck,
  UserRound,
  X,
} from 'lucide-react';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useParams, useSearchParams } from 'react-router-dom';

import { MessageComposer, MessageThread, PUBLIC_API, errorText, optionParts } from '../../components/agentChat/Conversation';
import { ModeIcon, TravelerPick } from '../../components/travel/SegmentUploadForm';
import { TripChanges, TripSwitchedNotice } from '../../components/travel/TripChanges';
import useToast from '../../hooks/useToast';
import { formatDatetime, formatWeekdayDate } from '../../utils/formatters';

/**
 * An admin's private page to talk to the travel agents about one trip: /agent-messages/:token.
 * No sign-in — the emailed link is the only credential, and it's this admin's alone (backend:
 * public_agent_messages.py / agent_conversation_service). One conversation per agent (flight,
 * train); the agent can offer ticket options, and "Book this one" tells them which to book.
 * Only the admins and the agent see these conversations.
 *
 * "Send to employee" on an agent's message sends that one message to the traveller, who sees it in
 * Travora and can reply (traveller_share_service). Their reply shows here, to admins only; "Send
 * to agent" puts it in the message box to edit and send on.
 */
const API = `${PUBLIC_API}/agent-messages`;
const POLL_MS = 30000;
const TRIP_TYPE_LABEL = { ONE_WAY: 'One way', ROUND_TRIP: 'Round trip', MULTI_CITY: 'Multi-city' };
const MODE_LABEL = { TRAIN: 'Train', FLIGHT: 'Flight', BUS: 'Bus' };
const BOOKER = { FLIGHT: 'Flight agent', TRAIN: 'Train agent' };
const EYEBROW = 'text-[10.5px] font-extrabold uppercase tracking-[0.08em] text-slate-400';

const legPosition = (index, count) => (count > 1 ? `${index + 1} of ${count}` : 'Journey');
const MAX_NOTE = 1000;
const firstName = (name) => String(name || '').trim().split(/\s+/)[0] || 'the traveller';

/** What "Send to agent" puts in the message box for the traveller's reply: their pick, then their words. */
function replyForAgent(reply, name) {
  const lines = [];
  if (reply.option) {
    const o = optionParts(reply.option);
    lines.push(`${name} would prefer option ${reply.option_index + 1}: ${[o.name, o.details, o.fare].filter(Boolean).join(' · ')}.`);
  }
  if (reply.body) lines.push(reply.body);
  return lines.join('\n\n');
}

/**
 * Under each of the agent's messages, admins only: "Send to employee" (with an optional note);
 * once sent, whether the traveller has replied, their reply (only admins see it), and "Send to
 * agent" to pass it on through the message box.
 */
function TravellerShare({ message, travellerName, viewerName, canForward, forwarding, onShare, onForward }) {
  const [open, setOpen] = useState(false);
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const share = message.share;
  const first = firstName(travellerName);
  const who = (name) => (name === viewerName ? 'you' : name);

  if (!share && !message.can_share) return null;

  if (!share) {
    if (!open) {
      return (
        <div className="mt-3 border-t border-slate-100 pt-2.5">
          <button
            type="button"
            onClick={() => setOpen(true)}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-bold text-slate-700 hover:border-brand/40 hover:bg-brand/[0.04] hover:text-brand"
          >
            <UserRound size={13} /> Send to employee
          </button>
        </div>
      );
    }
    const send = async (e) => {
      e.preventDefault();
      setBusy(true);
      setError('');
      try {
        await onShare(message.id, note.trim());
      } catch (err) {
        setError(errorText(err, 'Couldn’t send it. Try again.'));
        setBusy(false);
      }
    };
    return (
      <form onSubmit={send} className="mt-3 rounded-xl border border-slate-200 bg-slate-50/70 p-3.5">
        <p className="text-sm font-bold text-ink">Send this to {travellerName}?</p>
        <p className="mt-0.5 text-xs leading-relaxed text-slate-500">
          They get an email, and see this {message.kind === 'OPTIONS' ? 'list of options' : 'message'} when they open Travora
          {message.kind === 'OPTIONS' ? ', where they can pick the one they’d prefer' : ''}. Nothing else from this conversation goes to them, and only admins see their reply.
        </p>
        <label className="mt-3 block">
          <span className="text-xs font-semibold text-slate-600">Note for {first} (optional)</span>
          <textarea
            value={note}
            maxLength={MAX_NOTE}
            onChange={(e) => setNote(e.target.value)}
            rows={2}
            autoFocus
            placeholder={message.kind === 'OPTIONS' ? 'e.g. Please tell us which suits you by 5 pm today.' : 'e.g. Is this OK for you?'}
            className="mt-1 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-ink placeholder:text-slate-400 focus:border-brand focus:outline-none focus:ring-2 focus:ring-brand/20"
          />
        </label>
        {error ? <p className="mt-1.5 text-xs font-semibold text-red-600">{error}</p> : null}
        <div className="mt-2.5 flex justify-end gap-2">
          <button
            type="button"
            onClick={() => {
              setOpen(false);
              setError('');
            }}
            disabled={busy}
            className="rounded-lg px-3 py-1.5 text-xs font-bold text-slate-600 hover:bg-slate-100"
          >
            Cancel
          </button>
          <button type="submit" disabled={busy} className="inline-flex items-center gap-1.5 rounded-lg bg-brand px-3 py-1.5 text-xs font-bold text-white hover:bg-brand/90 disabled:opacity-50">
            <UserRound size={13} /> {busy ? 'Sending…' : 'Send to employee'}
          </button>
        </div>
      </form>
    );
  }

  const reply = share.reply;
  const status = reply ? null : share.open ? `Waiting for ${first}’s reply` : 'No reply — it was booked or chosen before they answered';
  return (
    <div className="mt-3 space-y-2 border-t border-slate-100 pt-2.5">
      <p className="flex flex-wrap items-center gap-x-1.5 gap-y-0.5 text-xs text-slate-500">
        <UserRound size={13} className="text-slate-400" />
        <span>
          Sent to <b className="font-semibold text-slate-700">{travellerName}</b> by {who(share.shared_by)} · {formatDatetime(share.shared_at)}
        </span>
        {status ? (
          <span className={`rounded-full px-2 py-px text-[11px] font-bold ${share.open ? 'bg-amber-100 text-amber-800' : 'bg-slate-100 text-slate-500'}`}>{status}</span>
        ) : null}
      </p>
      {share.note ? <p className="ml-5 text-xs italic text-slate-500">Your note: “{share.note}”</p> : null}
      {reply ? (
        <div className="rounded-xl border border-sky-200 bg-sky-50/70 px-3.5 py-3">
          <div className="flex flex-wrap items-baseline justify-between gap-x-3">
            <p className="text-[13px] font-bold text-ink">
              {travellerName}
              <span className="ml-1.5 text-[11px] font-semibold text-sky-700">Traveller · only admins see this</span>
            </p>
            <time className="text-[11px] tabular-nums text-slate-400">{formatDatetime(reply.replied_at)}</time>
          </div>
          {reply.option ? (
            <p className="mt-1.5 flex items-start gap-1.5 text-sm text-sky-950">
              <CheckCircle2 size={15} className="mt-0.5 flex-none text-sky-600" />
              <span>
                Prefers option {reply.option_index + 1}: <b>{optionParts(reply.option).name}</b>
                {optionParts(reply.option).details ? ` · ${optionParts(reply.option).details}` : ''}
                {optionParts(reply.option).fare ? ` · ${optionParts(reply.option).fare}` : ''}
              </span>
            </p>
          ) : null}
          {reply.body ? <p className="mt-1.5 whitespace-pre-wrap break-words text-sm leading-relaxed text-slate-700">{reply.body}</p> : null}
          <div className="mt-2.5">
            {share.forwarded ? (
              <p className="inline-flex items-center gap-1 text-xs font-semibold text-slate-500">
                <CornerDownRight size={13} /> Sent to the agent by {who(share.forwarded.by)} · {formatDatetime(share.forwarded.at)}
              </p>
            ) : canForward ? (
              <button
                type="button"
                onClick={() => onForward(share, replyForAgent(reply, first))}
                disabled={forwarding}
                className="inline-flex items-center gap-1.5 rounded-lg border border-sky-300 bg-white px-2.5 py-1.5 text-xs font-bold text-sky-800 hover:bg-sky-100 disabled:opacity-50"
              >
                <CornerDownRight size={13} /> {forwarding ? 'In the message box below' : 'Send to agent'}
              </button>
            ) : null}
          </div>
        </div>
      ) : null}
    </div>
  );
}

/** 'Impact level L4B; Eligible flight cabins: Economy; ...' -> chips, as on the agent's page. */
const eligibilityParts = (text) =>
  (text || '')
    .split(';')
    .map((part) => part.trim().replace(/\.$/, '').replace('Eligible flight cabins:', 'Flights:').replace('Eligible train classes:', 'Trains:'))
    .filter(Boolean);

function Shell({ children, wide = false }) {
  return (
    <div className="flex min-h-screen w-full items-start justify-center bg-slate-50 px-4 py-8 sm:py-12">
      <div className={`relative z-10 w-full ${wide ? 'max-w-6xl' : 'max-w-xl'}`}>
        <div className="mb-8 flex flex-col items-center gap-2">
          <img src="/assets/travora-si-logo.png" alt="Travora" className="h-16 w-auto object-contain sm:h-20" />
          <span className="text-[11px] font-bold uppercase tracking-[0.14em] text-slate-400">Booking conversation</span>
        </div>
        {children}
      </div>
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
    setForward({ shareId: share.id, mode: current.mode });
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
            The trip may have been cancelled, or this link may belong to someone who’s no longer an admin.
          </p>
        </div>
      </Shell>
    );
  }

  const segments = data.segments;
  const booked = segments.filter((s) => s.ticketed).length;

  return (
    <Shell wide>
      {data.switched_to_self ? <TripSwitchedNotice notice={data.notice} switchedAt={data.switched_at} className="mb-4" /> : null}
      <TripChanges changes={data.changes} className="mb-6" />
      <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,5fr)_minmax(0,7fr)]">
        <aside aria-label="Trip details" className="space-y-3 lg:sticky lg:top-6">
          <section className="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-sm">
            <div className="border-b border-slate-100 bg-brand/[0.04] px-5 py-5">
              <div className="flex items-center justify-between gap-3">
                <span className="rounded-full bg-brand/10 px-2.5 py-1 text-[11px] font-extrabold tracking-wide text-brand">{data.reference}</span>
                <span className="text-xs font-semibold text-slate-500 tabular-nums">
                  {booked} of {segments.length} booked
                </span>
              </div>
              <p className={`${EYEBROW} mt-4`}>Traveller</p>
              <h1 className="mt-0.5 text-2xl font-extrabold leading-tight text-ink">{data.employee_name}</h1>
              <p className="mt-1 text-sm text-slate-500">
                {TRIP_TYPE_LABEL[data.trip_type] || data.trip_type} · {segments.length} {segments.length === 1 ? 'leg' : 'legs'}
              </p>
            </div>
            <div className="px-5 py-5">
              <h2 className={EYEBROW}>Itinerary</h2>
              <ol className="mt-3 space-y-3">
                {segments.map((seg, i) => (
                  <li key={seg.seq} className={`rounded-xl border p-3.5 ${seg.ticketed ? 'border-emerald-200 bg-emerald-50/40' : 'border-slate-200'}`}>
                    <div className="flex items-start justify-between gap-3">
                      <div className="min-w-0">
                        <span className="flex items-center gap-1.5 text-[11px] font-bold uppercase tracking-wide text-slate-500">
                          <ModeIcon mode={seg.mode} className="text-slate-400" />
                          {legPosition(i, segments.length)} · {MODE_LABEL[seg.mode] || seg.mode}
                        </span>
                        <p className="mt-1 flex flex-wrap items-center gap-x-2 text-base font-bold text-ink">
                          <span>{seg.from_city}</span>
                          <ArrowRight size={14} className="text-slate-400" />
                          <span>{seg.to_city}</span>
                        </p>
                        <p className="mt-0.5 flex items-center gap-1.5 text-[13px] text-slate-500">
                          <CalendarDays size={13} className="text-slate-400" /> {formatWeekdayDate(seg.travel_date) || 'Date to be confirmed'}
                        </p>
                        <p className="mt-1 text-[11px] font-semibold text-slate-400">
                          {seg.booked_by === 'SELF'
                            ? 'Booked by the traveller'
                            : `Booked by the ${seg.booked_by === 'DESK' ? 'Travel Desk' : (BOOKER[seg.mode] || 'travel agent').toLowerCase()}`}
                        </p>
                      </div>
                      {seg.ticketed ? (
                        <span className="inline-flex flex-none items-center gap-1 rounded-full bg-emerald-100 px-2 py-0.5 text-[11px] font-bold text-emerald-700">
                          <CheckCircle2 size={12} /> Booked
                        </span>
                      ) : (
                        <span className="flex-none rounded-full bg-amber-100 px-2 py-0.5 text-[11px] font-bold text-amber-800">To book</span>
                      )}
                    </div>
                    {seg.pick && !seg.ticketed ? (
                      <div className="mt-3">
                        <TravelerPick pick={seg.pick} />
                      </div>
                    ) : null}
                  </li>
                ))}
              </ol>
            </div>
            {data.notes ? (
              <div className="px-5 pb-5">
                <h2 className={EYEBROW}>Notes from the traveller</h2>
                <p className="mt-2 rounded-lg border-l-[3px] border-brand bg-slate-50 px-3 py-2.5 text-sm text-slate-700">{data.notes}</p>
              </div>
            ) : null}
            {data.entitlement_text ? (
              <div className="border-t border-slate-100 px-5 py-4">
                <h2 className={EYEBROW}>Eligible for</h2>
                <div className="mt-2 flex flex-wrap gap-1.5">
                  {eligibilityParts(data.entitlement_text).map((part) => (
                    <span key={part} className="rounded-full bg-slate-100 px-2.5 py-1 text-xs font-semibold text-slate-700">
                      {part}
                    </span>
                  ))}
                </div>
              </div>
            ) : null}
          </section>
          <p className="flex items-start gap-1.5 px-1 text-[11.5px] text-slate-400">
            <ShieldCheck size={13} className="mt-px flex-none" />
            This link is yours alone ({data.viewer_name}) and needs no sign-in — don’t forward it. Only admins and the agent see these messages.
          </p>
        </aside>

        <section aria-label="Conversations" className="space-y-4">
          <div>
            <h2 className="text-lg font-extrabold text-ink">Talk to the travel agents</h2>
            <p className="mt-0.5 max-w-[62ch] text-sm text-slate-500">
              The agent books a leg only after one of you chooses its ticket: press <b className="font-semibold text-slate-600">Book this one</b> on the
              option you want. Each message is emailed to the agent, and you’re emailed when they write.
              To ask {data.employee_name} what they’d prefer, use <b className="font-semibold text-slate-600">Send to employee</b> on an agent’s message. Only admins see their reply.
            </p>
          </div>

          {!conversations.length ? (
            <p className="rounded-xl border border-dashed border-slate-200 bg-white px-4 py-8 text-center text-sm text-slate-500">
              No travel agent has this trip — the Travel Desk is booking it.
            </p>
          ) : (
            <>
              {conversations.length > 1 ? (
                <div role="tablist" aria-label="Agents" className="flex gap-1 rounded-xl border border-slate-200 bg-white p-1 shadow-sm">
                  {conversations.map((c) => (
                    <button
                      key={c.mode}
                      type="button"
                      role="tab"
                      aria-selected={current?.mode === c.mode}
                      onClick={() => {
                        setMode(c.mode);
                        if (forward && forward.mode !== c.mode) stopPassingOn();
                      }}
                      className={`flex flex-1 items-center justify-center gap-2 rounded-lg px-3 py-2 text-sm font-bold transition-colors ${
                        current?.mode === c.mode ? 'bg-brand text-white' : 'text-slate-600 hover:bg-slate-50'
                      }`}
                    >
                      <MessageSquare size={15} /> {c.title}
                      {c.messages.length ? (
                        <span className={`rounded-full px-1.5 text-[11px] tabular-nums ${current?.mode === c.mode ? 'bg-white/20' : 'bg-slate-100 text-slate-600'}`}>
                          {c.messages.length}
                        </span>
                      ) : null}
                    </button>
                  ))}
                </div>
              ) : null}

              {current ? (
                <div className="space-y-3">
                  <p className="text-xs text-slate-500">
                    <span className="font-bold text-slate-700">{current.title}</span>
                    {current.agent_email ? ` · ${current.agent_email}` : ''}
                  </p>
                  <MessageThread
                    messages={current.messages}
                    fileUrl={(id) => `${API}/${encodeURIComponent(token)}/files/${id}`}
                    onChoose={choose}
                    canChoose={current.can_post}
                    bookedLegs={bookedLegs}
                    choosingKey={choosingKey}
                    travellerName={firstName(data.employee_name)}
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
                        />
                      ) : null
                    }
                  />
                  {current.can_post ? (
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
                              Passing on {firstName(data.employee_name)}’s reply. Edit it before sending if you need to — the agent sees it marked as the traveller’s reply.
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
                    <p className="flex items-center gap-2 rounded-xl border border-slate-200 bg-white px-4 py-3 text-sm text-slate-500">
                      <Lock size={14} className="flex-none" />
                      {data.switched_to_self
                        ? 'This trip has been changed to self booking, so the conversation is closed.'
                        : current.link_cancelled
                          ? `The ${current.title.toLowerCase()}'s booking link was cancelled when this trip was changed to self booking. Once the Travel Desk sends it to them again, you can write here.`
                          : data.open
                          ? 'This agent no longer has this trip, so the conversation is closed.'
                          : 'Every ticket is booked, so this conversation is closed.'}
                    </p>
                  )}
                </div>
              ) : null}
            </>
          )}
        </section>
      </div>
    </Shell>
  );
}
