import { FileText, Loader2, Lock, X } from 'lucide-react';
import { useCallback, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useLocation, useNavigate } from 'react-router-dom';

import useBodyScrollLock from '../../hooks/useBodyScrollLock';
import useToast from '../../hooks/useToast';
import { reimbursementApi } from '../../services/reimbursementApi';
import { useTourStore } from '../../store/tourStore';
import { formatDate, formatDatetime, formatWeekdayDate } from '../../utils/formatters';
import { fareText } from '../agentChat/Conversation';

/**
 * What the travel desk sent the signed-in person from the travel agent about their own trip, as
 * a pop-up when they open Travora (backend: traveller_share_service). An admin chose to send this
 * one message — ticket options or a message — from their conversation with the agent; the
 * traveller can pick the option they'd prefer and/or write a reply, which only the admins see.
 *
 * It pops up by itself for anything new, also while Travora is open (checked every few minutes),
 * but not during a welcome tour. "Later" (or Esc) puts it away until Travora is next opened; the
 * email and the bell's link (/travel-requests?desk=open) open it again. What's typed is kept while
 * Travora stays open.
 */
const POLL_MS = 5 * 60 * 1000;
const LATER_KEY = 'travora.travellerMessages.later';
const MAX_REPLY = 4000;
const RANK = ['1st', '2nd', '3rd'];
const MODE_WORD = { FLIGHT: 'flight', TRAIN: 'train', BUS: 'bus' };

/** The ones put away with "Later" in this browser session — they don't pop up again until next time. */
function readLater() {
  try {
    return new Set(JSON.parse(sessionStorage.getItem(LATER_KEY) || '[]'));
  } catch {
    return new Set();
  }
}

function writeLater(ids) {
  try {
    sessionStorage.setItem(LATER_KEY, JSON.stringify([...ids]));
  } catch {
    /* a private window: it may pop up again, nothing worse */
  }
}

/** '01:15' -> '1h 15m'. */
function durationText(value) {
  const match = /^(\d{1,2}):(\d{2})$/.exec(value || '');
  if (!match) return value || '';
  const [h, m] = [Number(match[1]), Number(match[2])];
  return [h ? `${h}h` : '', m ? `${m}m` : ''].filter(Boolean).join(' ') || '0m';
}

function OptionChoices({ item, choice, onChoose }) {
  const message = item.message;
  const legDate = message.leg_date;
  return (
    <fieldset>
      <legend className="flex w-full flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5">
        <span className="text-sm font-bold text-ink">{message.leg_heading || 'Options'}</span>
        <span className="text-xs text-slate-500">Pick one, and add a note below if you like</span>
      </legend>
      <div className="mt-2.5 space-y-2">
        {message.options.map((o, i) => {
          const tag = message.option_tags?.[i] || {};
          const checked = choice === i;
          const nextDay = Boolean(o.depart_date && o.arrive_date && o.arrive_date > o.depart_date);
          const otherDay = o.depart_date && legDate && o.depart_date !== legDate ? formatDate(o.depart_date) : null;
          const name = [o.name, o.number].filter(Boolean).join(' ') || `Option ${i + 1}`;
          return (
            <label
              key={i}
              className={`grid cursor-pointer grid-cols-[auto_minmax(0,1fr)_auto] items-start gap-x-3 rounded-xl border px-3.5 py-3 transition-colors ${
                checked ? 'border-brand bg-brand/[0.05] ring-1 ring-brand' : 'border-slate-200 hover:border-slate-300 hover:bg-slate-50/70'
              }`}
            >
              <input
                type="radio"
                name={`preferred-${item.id}`}
                checked={checked}
                onChange={() => onChoose(i)}
                className="mt-1 h-4 w-4 accent-[#116149]"
                aria-label={`Option ${i + 1}: ${name}`}
              />
              <span className="min-w-0">
                <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
                  <span className="text-sm font-bold text-ink">{name}</span>
                  {tag.traveller_rank ? (
                    <span className="rounded-full bg-brand/10 px-1.5 py-px text-[10.5px] font-bold text-brand">
                      Your {RANK[tag.traveller_rank - 1]} choice
                    </span>
                  ) : null}
                  {tag.lowest ? <span className="rounded-full bg-emerald-100 px-1.5 py-px text-[10.5px] font-bold text-emerald-800">Lowest fare</span> : null}
                </span>
                <span className="mt-1 block text-[13px] tabular-nums text-slate-600">
                  <b className="font-bold text-ink">{o.depart_time || '—'}</b>
                  {o.from_station ? ` ${o.from_station}` : ''}
                  <span className="px-1.5 text-slate-400">→</span>
                  <b className="font-bold text-ink">{o.arrive_time || '—'}</b>
                  {nextDay ? <sup className="ml-0.5 text-[10px] font-bold text-amber-700">+1</sup> : null}
                  {o.to_station ? ` ${o.to_station}` : ''}
                </span>
                {[otherDay, o.duration ? durationText(o.duration) : null, o.travel_class, o.fare_type].some(Boolean) ? (
                  <span className="mt-0.5 block text-xs text-slate-500">
                    {[otherDay, o.duration ? durationText(o.duration) : null, o.travel_class, o.fare_type].filter(Boolean).join(' · ')}
                  </span>
                ) : null}
                {o.note ? <span className="mt-0.5 block text-xs italic text-slate-500">{o.note}</span> : null}
              </span>
              <span className="text-right text-sm font-extrabold tabular-nums text-ink">{fareText(o.fare_inr) || '—'}</span>
            </label>
          );
        })}
      </div>
      {choice != null ? (
        <button type="button" onClick={() => onChoose(null)} className="mt-2 text-xs font-bold text-slate-500 hover:text-ink hover:underline">
          Clear my pick
        </button>
      ) : null}
    </fieldset>
  );
}

export default function TravellerMessagesPopup() {
  const [items, setItems] = useState([]);
  const [open, setOpen] = useState(false);
  const [index, setIndex] = useState(0);
  const [drafts, setDrafts] = useState({}); // share id -> {body, option}
  const [sending, setSending] = useState(false);
  const [opening, setOpening] = useState(null);
  const [error, setError] = useState('');
  const openRef = useRef(false);
  const dialog = useRef(null);
  const touring = useTourStore((s) => Boolean(s.active));
  const location = useLocation();
  const navigate = useNavigate();
  const { showToast } = useToast();
  const asked = new URLSearchParams(location.search).get('desk') === 'open';

  const show = useCallback((at) => {
    setIndex(at);
    setError('');
    openRef.current = true;
    setOpen(true);
  }, []);

  const load = useCallback(async () => {
    try {
      const { data } = await reimbursementApi.travellerMessages();
      setItems(data);
      setIndex((i) => Math.min(i, Math.max(0, data.length - 1)));
      return data;
    } catch {
      return null;
    }
  }, []);

  // When Travora opens, then every few minutes: pop up for anything not put away with "Later".
  useEffect(() => {
    let alive = true;
    const check = async () => {
      if (document.visibilityState !== 'visible') return;
      const data = await load();
      if (!alive || !data || openRef.current) return;
      const later = readLater();
      const first = data.findIndex((item) => !later.has(item.id));
      if (first >= 0) show(first);
    };
    check();
    const timer = setInterval(check, POLL_MS);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, [load, show]);

  // The email's and the bell's link: open it whatever was put away.
  useEffect(() => {
    if (!asked) return;
    const params = new URLSearchParams(location.search);
    params.delete('desk');
    navigate({ pathname: location.pathname, search: params.toString() ? `?${params}` : '' }, { replace: true });
    load().then((data) => {
      if (data?.length) show(0);
      else if (data) showToast('Nothing’s waiting for your reply right now.', 'info');
    });
  }, [asked, load, location.pathname, location.search, navigate, show, showToast]);

  const visible = open && !touring && items.length > 0;
  useBodyScrollLock(visible);

  const later = useCallback(() => {
    writeLater(new Set([...readLater(), ...items.map((item) => item.id)]));
    openRef.current = false;
    setOpen(false);
  }, [items]);

  useEffect(() => {
    if (!visible) return undefined;
    dialog.current?.focus();
    const onKey = (e) => e.key === 'Escape' && !sending && later();
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [visible, later, sending]);

  if (!visible) return null;

  const pos = Math.min(index, items.length - 1);
  const item = items[pos];
  const message = item.message;
  const isOptions = message.kind === 'OPTIONS' && message.options?.length > 0;
  const word = MODE_WORD[message.mode] || 'ticket';
  const agent = (message.sender_name || 'travel agent').toLowerCase();
  const draft = drafts[item.id] || { body: '', option: null };
  const setDraft = (patch) => setDrafts((all) => ({ ...all, [item.id]: { ...draft, ...patch } }));
  const ready = !sending && Boolean(draft.body.trim() || draft.option != null);
  // The leg's day for options; the trip's dates for a message about the whole trip.
  const tripDate = message.leg_date
    ? formatWeekdayDate(message.leg_date)
    : [item.start_date, item.end_date !== item.start_date ? item.end_date : null].filter(Boolean).map(formatDate).join(' – ');

  async function openFile(file) {
    setOpening(file.id);
    try {
      const res = await reimbursementApi.travellerMessageFileBlob(item.id, file.id);
      window.open(URL.createObjectURL(res.data), '_blank', 'noopener');
    } catch {
      showToast(`Couldn’t open ${file.filename}`, 'error');
    } finally {
      setOpening(null);
    }
  }

  async function send(e) {
    e.preventDefault();
    if (!ready) return;
    setSending(true);
    setError('');
    try {
      const { data } = await reimbursementApi.travellerReply(item.id, {
        body: draft.body.trim() || null,
        option_index: isOptions ? draft.option : null,
      });
      setItems(data);
      showToast('Reply sent. The admins booking your trip will take it from here.', 'success');
      if (!data.length) {
        openRef.current = false;
        setOpen(false);
      } else {
        setIndex(Math.min(pos, data.length - 1));
      }
    } catch (err) {
      const detail = err?.response?.data?.detail;
      const text = typeof detail === 'string' ? detail : 'Couldn’t send your reply. Check your connection and try again.';
      if (err?.response?.status === 409 || err?.response?.status === 404) {
        // Answered already, or the tickets are being booked: it's no longer waiting.
        const fresh = await load();
        showToast(text, 'info');
        if (fresh && !fresh.length) {
          openRef.current = false;
          setOpen(false);
        }
      } else {
        setError(text);
      }
    } finally {
      setSending(false);
    }
  }

  // Portaled to <body> (a transformed page ancestor would trap `fixed`); z-[55]: above the page,
  // below toasts (z-60).
  return createPortal(
    <div className="fixed inset-0 z-[55] flex items-center justify-center bg-slate-900/50 p-3 backdrop-blur-[2px] sm:p-6">
      <form
        ref={dialog}
        tabIndex={-1}
        onSubmit={send}
        role="dialog"
        aria-modal="true"
        aria-labelledby="traveller-message-title"
        aria-describedby="traveller-message-from"
        className={`flex max-h-full w-full flex-col overflow-hidden rounded-2xl bg-white shadow-2xl outline-none ${isOptions ? 'max-w-[720px]' : 'max-w-[560px]'}`}
      >
        <header className="border-b border-slate-100 px-5 pb-4 pt-5 sm:px-6">
          <div className="flex items-start justify-between gap-4">
            <div className="min-w-0">
              <p className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs font-semibold text-slate-500">
                <span className="rounded-full bg-brand/10 px-2 py-0.5 font-extrabold tracking-wide text-brand">{item.reference}</span>
                <span>{item.route}</span>
                {tripDate ? <span className="text-slate-400">{tripDate}</span> : null}
              </p>
              <h2 id="traveller-message-title" className="mt-2.5 text-xl font-extrabold leading-snug text-ink">
                {isOptions ? `Which ${word} would you prefer?` : 'A message about your trip'}
              </h2>
              <p id="traveller-message-from" className="mt-1 text-sm text-slate-500">
                {item.shared_by} sent you {isOptions ? 'these options' : 'this'} from the {agent} · {formatDatetime(item.shared_at)}
              </p>
            </div>
            <div className="flex flex-none items-center gap-1">
              {items.length > 1 ? (
                <span className="mr-1 text-xs font-semibold tabular-nums text-slate-400">
                  {pos + 1} of {items.length}
                </span>
              ) : null}
              <button
                type="button"
                onClick={later}
                className="-mr-1.5 rounded-lg p-1.5 text-slate-400 hover:bg-slate-100 hover:text-slate-600"
                aria-label="Close and reply later"
              >
                <X size={18} />
              </button>
            </div>
          </div>
        </header>

        <div className="min-h-0 flex-1 space-y-5 overflow-y-auto overscroll-contain px-5 py-5 sm:px-6">
          {item.note ? (
            <figure className="rounded-xl border-l-[3px] border-brand bg-slate-50 px-3.5 py-2.5">
              <figcaption className="text-xs font-bold text-slate-500">Note from {item.shared_by}</figcaption>
              <blockquote className="mt-0.5 whitespace-pre-wrap break-words text-sm leading-relaxed text-slate-700">{item.note}</blockquote>
            </figure>
          ) : null}

          {message.body ? (
            <div>
              <p className="text-xs font-bold text-slate-500">The {agent} wrote</p>
              <p className="mt-1 whitespace-pre-wrap break-words rounded-xl border border-slate-200 px-3.5 py-2.5 text-sm leading-relaxed text-slate-700">
                {message.body}
              </p>
            </div>
          ) : null}

          {isOptions ? <OptionChoices item={item} choice={draft.option} onChoose={(option) => setDraft({ option })} /> : null}

          {message.files?.length ? (
            <div className="flex flex-wrap gap-1.5">
              {message.files.map((f) => (
                <button
                  key={f.id}
                  type="button"
                  onClick={() => openFile(f)}
                  disabled={opening === f.id}
                  className="inline-flex max-w-full items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-semibold text-ink hover:bg-slate-50 disabled:opacity-60"
                >
                  {opening === f.id ? <Loader2 size={13} className="flex-none animate-spin text-slate-400" /> : <FileText size={13} className="flex-none text-slate-400" />}
                  <span className="truncate">{f.filename}</span>
                </button>
              ))}
            </div>
          ) : null}

          <label className="block">
            <span className="text-sm font-bold text-ink">{isOptions ? 'Anything to add?' : 'Your reply'}</span>
            {isOptions ? <span className="ml-1.5 text-xs text-slate-400">optional</span> : null}
            <textarea
              value={draft.body}
              maxLength={MAX_REPLY}
              onChange={(e) => setDraft({ body: e.target.value })}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) send(e);
              }}
              rows={3}
              placeholder={isOptions ? 'e.g. The morning flight works best, I have a meeting at 11.' : 'Write your reply…'}
              className="mt-1.5 w-full resize-y rounded-xl border border-slate-200 px-3 py-2 text-sm text-ink placeholder:text-slate-400 focus:border-brand focus:outline-none focus:ring-2 focus:ring-brand/20"
            />
          </label>
          {error ? (
            <p role="alert" className="rounded-xl bg-red-50 px-3.5 py-2.5 text-[13px] font-semibold text-red-800">
              {error}
            </p>
          ) : null}
        </div>

        <footer className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2.5 border-t border-slate-100 bg-white px-5 py-3.5 sm:px-6">
          <p className="flex items-center gap-1.5 text-xs text-slate-500">
            <Lock size={12} className="flex-none" /> Only the admins booking your trip see your reply.
          </p>
          <div className="ml-auto flex items-center gap-2">
            <button type="button" onClick={later} disabled={sending} className="rounded-lg px-4 py-2 text-sm font-bold text-slate-600 hover:bg-slate-100">
              Later
            </button>
            <button
              type="submit"
              disabled={!ready}
              className="inline-flex items-center gap-1.5 rounded-lg bg-brand px-4 py-2 text-sm font-bold text-white hover:bg-brand/90 disabled:cursor-not-allowed disabled:opacity-40"
            >
              {sending ? <Loader2 size={14} className="animate-spin" /> : null}
              {sending ? 'Sending…' : 'Send reply'}
            </button>
          </div>
        </footer>
      </form>
    </div>,
    document.body,
  );
}
