import { ArrowLeft, Check, Loader2, Lock, PencilLine, Plus, Undo2, X } from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';
import { createPortal } from 'react-dom';

import useBodyScrollLock from '../../hooks/useBodyScrollLock';
import { reimbursementApi } from '../../services/reimbursementApi';
import { formatWeekdayDate } from '../../utils/formatters';
import { apiError } from '../admin/AdminEditParts';
import DateInput from '../ui/DateInput';
import LegPicker, { pickDone, segmentComplete, shiftJourney } from './LegPicker';
import { COMPANY, SELF } from './legBooking';
import { EYEBROW, FIELD, LegBookerSwitch, MODES } from './TravelRequestFormParts';
import { ChangeDiffList } from './TripChangeHistory';
import { MODE_NAME, pickSummary } from './travelRequestView';
import { changesSomething, classifyChange, inTravelOrder, markAirTravel, REASON_MAX, REASON_MIN, sameRouteAndDay, touchesFlights } from './tripChange';
import useCitySuggestions from './useCitySuggestions';

/*
 * "Request a change" on an approved or booked trip (travel_change_service on the server): the
 * traveller changes a leg's date, cities, mode or who books it, removes legs and adds new ones,
 * says why, checks the change before → after, and sends it for approval on the Travel requests
 * route (no notice period). Until it's approved the trip and its tickets stay as they are.
 *
 * Legs dated before today have gone: they're shown locked — unless IT Admin reopened the trip after
 * an issue was reported (form.reopened_issue): then every leg can change and dates can be past. A leg the company books that's new or
 * changed needs its choice of travel (LegPicker), as on a new request: a train or bus leg moved
 * to another day carries its Leave after / Reach by along; a flight is chosen again.
 */

const norm = (v) => String(v ?? '').trim().toLowerCase();
const cap = (s) => (s ? s.charAt(0).toUpperCase() + s.slice(1) : s);
const STATUS_TAG = {
  changed: ['Changed', 'bg-amber-50 text-amber-800'],
  replaced: ['Replaced', 'bg-sky-50 text-sky-800'],
  new: ['New leg', 'bg-emerald-50 text-emerald-700'],
  removed: ['Removed', 'bg-rose-50 text-rose-700'],
};

let newLegCount = 0;

function startingLegs(form) {
  return (form?.legs || []).map((l) => ({
    uid: `s${l.seq}`,
    seq: l.seq,
    mode: l.mode,
    from_city: l.from_city || '',
    to_city: l.to_city || '',
    travel_date: l.travel_date || '',
    booked_by: l.booked_by === SELF ? SELF : COMPANY,
    removed: false,
  }));
}

export default function ChangeTripDialog({ request, onClose, onSubmitted }) {
  useBodyScrollLock(true);
  const [form, setForm] = useState(undefined);
  const [loadError, setLoadError] = useState('');
  const [legs, setLegs] = useState([]);
  const [picks, setPicks] = useState({});
  const [changingPick, setChangingPick] = useState(() => new Set());
  const [reason, setReason] = useState('');
  const [step, setStep] = useState('edit');
  const [showErrors, setShowErrors] = useState(false);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [cityQ, setCityQ] = useState('');
  const [editingCity, setEditingCity] = useState(false);
  const cities = useCitySuggestions(cityQ);

  useEffect(() => {
    let cancelled = false;
    reimbursementApi
      .travelChangeForm(request.id)
      .then((res) => {
        if (cancelled) return;
        setForm(res.data);
        setLegs(startingLegs(res.data));
      })
      .catch((err) => {
        if (!cancelled) setLoadError(apiError(err, 'Could not load your trip. Try again.'));
      });
    return () => {
      cancelled = true;
    };
  }, [request.id]);

  useEffect(() => {
    const onKey = (e) => {
      if (e.key === 'Escape' && !busy) onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [busy, onClose]);

  const original = useMemo(() => new Map((form?.legs || []).map((l) => [l.seq, l])), [form]);
  const today = form?.today || '';
  // Reopened by IT Admin after an issue (trip_issue_service): past legs and dates are allowed.
  const reopened = form?.reopened_issue || null;
  const active = legs.filter((l) => !l.removed);
  const segKey = (leg) => `chg${request.id}|${leg.uid}|${leg.mode}|${norm(leg.from_city)}|${norm(leg.to_city)}|${leg.travel_date}`;

  /** How a leg stands against the trip: same, changed, replaced (mode or booker changed), new, removed. */
  const legStatus = (leg) => {
    if (leg.removed) return 'removed';
    const old = leg.seq != null ? original.get(leg.seq) : null;
    if (!old) return 'new';
    if (old.mode !== leg.mode || old.booked_by !== leg.booked_by) return 'replaced';
    return sameRouteAndDay(old, leg) ? 'same' : 'changed';
  };

  // Each company leg's choice of travel: chosen here, else what it had (as it was when the leg
  // didn't move; moved to another day, a train or bus leg's times move with it — a flight is
  // chosen again).
  const effective = {};
  active.forEach((leg) => {
    if (leg.booked_by !== COMPANY) return;
    const key = segKey(leg);
    if (picks[key]) {
      effective[key] = picks[key];
      return;
    }
    const old = leg.seq != null ? original.get(leg.seq) : null;
    if (!old || old.mode !== leg.mode || old.booked_by !== COMPANY || !old.pick) return;
    if (sameRouteAndDay(old, leg)) effective[key] = old.pick;
    else if (old.pick.choice !== 'option') effective[key] = shiftJourney(old.pick, old.travel_date, leg.travel_date);
  });

  const isLocked = (leg) => Boolean(leg.seq != null && original.get(leg.seq)?.locked);
  const seg = (leg) => ({
    key: segKey(leg),
    mode: leg.mode,
    from: leg.from_city,
    to: leg.to_city,
    date: leg.travel_date,
    index: active.indexOf(leg),
    count: active.length,
  });
  const companyLegs = active.filter((l) => l.booked_by === COMPANY);
  const pickable = companyLegs.filter((l) => !isLocked(l) && (legStatus(l) !== 'same' || changingPick.has(l.uid)));
  const unchangedCompany = companyLegs.filter((l) => !pickable.includes(l));

  const after = inTravelOrder(active).map((leg) => ({
    seq: leg.seq,
    mode: leg.mode,
    from_city: leg.from_city.trim(),
    to_city: leg.to_city.trim(),
    travel_date: leg.travel_date,
    booked_by: leg.booked_by,
    pick: leg.booked_by === COMPANY ? effective[segKey(leg)] || null : null,
  }));
  const diff = form ? markAirTravel(classifyChange(form.legs, after), form.air_travel) : [];

  const update = (uid, patch) => setLegs((ls) => ls.map((l) => (l.uid === uid ? { ...l, ...patch } : l)));
  const cityProps = (uid, field) => ({
    onChange: (e) => {
      setCityQ(e.target.value);
      update(uid, { [field]: e.target.value });
    },
    onFocus: () => setEditingCity(true),
    onBlur: () => setEditingCity(false),
  });
  const addLeg = () => {
    const last = active[active.length - 1];
    newLegCount += 1;
    setLegs((ls) => [
      ...ls,
      {
        uid: `n${newLegCount}`,
        seq: null,
        mode: last?.mode || 'FLIGHT',
        from_city: last?.to_city || '',
        to_city: '',
        travel_date: '',
        booked_by: last?.booked_by || COMPANY,
        removed: false,
      },
    ]);
  };
  const removeLeg = (leg) => {
    if (leg.seq == null) setLegs((ls) => ls.filter((l) => l.uid !== leg.uid));
    else update(leg.uid, { removed: true });
  };
  const undoLeg = (leg) => {
    const old = original.get(leg.seq);
    update(leg.uid, {
      removed: false,
      mode: old.mode,
      from_city: old.from_city || '',
      to_city: old.to_city || '',
      travel_date: old.travel_date || '',
      booked_by: old.booked_by === SELF ? SELF : COMPANY,
    });
    setChangingPick((prev) => {
      const next = new Set(prev);
      next.delete(leg.uid);
      return next;
    });
  };

  /** What's wrong with the change as it stands ('' when it can be reviewed). */
  const problem = () => {
    for (const [i, leg] of active.entries()) {
      const n = active.length > 1 ? `leg ${i + 1}` : 'the leg';
      if (!leg.from_city.trim() || !leg.to_city.trim()) return `Enter where ${n} goes from and to.`;
      if (norm(leg.from_city) === norm(leg.to_city)) return `${cap(n)} starts and ends in the same city.`;
      if (!leg.travel_date) return `Choose a date for ${n}.`;
      if (!reopened && legStatus(leg) !== 'same' && !isLocked(leg) && leg.travel_date < today) return `The date of ${n} is in the past.`;
    }
    if (pickable.some((l) => !segmentComplete(seg(l)) || !pickDone(effective[segKey(l)], seg(l)))) {
      return 'Choose how you’ll travel on the legs the company books that are new or changed.';
    }
    if (!changesSomething(diff)) return 'Nothing has changed yet: change, remove or add a leg first.';
    if (reason.trim().length < REASON_MIN) return 'Say why the trip needs to change.';
    return '';
  };

  const review = () => {
    const p = problem();
    setShowErrors(true);
    setError(p);
    if (!p) setStep('review');
  };

  const submit = async () => {
    setBusy(true);
    setError('');
    try {
      const res = await reimbursementApi.travelSubmitChange(request.id, { reason: reason.trim(), legs: after });
      onSubmitted?.(res.data);
    } catch (err) {
      setError(apiError(err, 'Could not send the change. Try again.'));
      setStep('edit');
    } finally {
      setBusy(false);
    }
  };

  const ticketedCompany = diff.some((e) => e.kind !== 'KEEP' && e.kind !== 'ADD' && e.ticketed && e.old?.booked_by === COMPANY);
  const ticketedSelf = diff.some((e) => e.kind !== 'KEEP' && e.kind !== 'ADD' && e.ticketed && e.old?.booked_by === SELF);
  const ref = form?.reference || '';

  let body;
  if (loadError) {
    body = (
      <p role="alert" className="text-[12.5px] text-rose-700">
        {loadError}
      </p>
    );
  } else if (form === undefined) {
    body = (
      <p className="flex items-center gap-2 text-[12.5px] text-slate-500">
        <Loader2 size={14} className="animate-spin" /> Loading your trip…
      </p>
    );
  } else if (!form.can_change) {
    body = (
      <p role="alert" className="rounded-[10px] border border-amber-200 bg-amber-50 px-3 py-2.5 text-[12.5px] text-amber-900">
        {form.why_not}
      </p>
    );
  } else if (step === 'review') {
    body = (
      <div className="space-y-4">
        <section>
          <p className={EYEBROW}>Your trip, before and after</p>
          <ChangeDiffList diff={diff} viewer="traveller" />
        </section>
        <section>
          <p className={EYEBROW}>Why</p>
          <p className="whitespace-pre-wrap break-words rounded-[10px] border border-slate-200 bg-white px-3 py-2 text-[12.5px] text-slate-700">{reason.trim()}</p>
        </section>
        <section className="rounded-[11px] border border-sky-200 bg-sky-50 px-3 py-2.5 text-[12px] text-sky-950">
          <b className="mb-1 block text-[12.5px]">What happens next</b>
          <ul className="list-disc space-y-0.5 pl-4">
            <li>It goes for approval on the same route as a travel request. Changes have no notice period.</li>
            <li>Until it’s approved, your trip and its tickets stay as they are. If it’s rejected, nothing changes.</li>
            {ticketedCompany ? <li>Once it’s approved, the travel agent cancels or reschedules the company’s tickets and books any new legs. Any charges are recorded on the trip.</li> : null}
            {ticketedSelf ? <li>Once it’s approved, you cancel or rebook the tickets you booked and enter any charges, which you can claim.</li> : null}
            {touchesFlights(diff) && form?.air_travel?.needs_approval ? (
              form.air_travel.approved_for_trip ? (
                <li>Air travel is already approved for this trip, so your flights need no exception. Approvers see them highlighted.</li>
              ) : (
                <li>Your level needs air travel approved, so this change goes to the travel exception approvers first.</li>
              )
            ) : null}
          </ul>
        </section>
      </div>
    );
  } else {
    // The leg's Corporate booking / Self booked switch sits on a line under its fields.
    const grid = 'sm:grid-cols-[26px_104px_minmax(0,1fr)_minmax(0,1fr)_140px_28px]';
    body = (
      <div className="space-y-4">
        <p className="text-[12.5px] leading-relaxed text-slate-600">
          Change a leg’s date, cities or mode, choose who books it, remove legs or add new ones. Your trip stays as it is until the change is approved.
        </p>
        {reopened ? (
          <div className="rounded-lg border border-sky-200 bg-sky-50 px-3 py-2 text-[12.5px] leading-relaxed text-sky-900">
            <b>IT Admin reopened this trip</b> after the issue you reported, for one change. You can change legs you’ve already travelled and use past dates.
            {reopened.admin_note ? <span className="mt-1 block text-sky-800">IT Admin: “{reopened.admin_note}”</span> : null}
          </div>
        ) : null}
        <section className="space-y-2" aria-label="Legs">
          <p className={EYEBROW}>Legs</p>
          {legs.map((leg) => {
            const status = legStatus(leg);
            const old = leg.seq != null ? original.get(leg.seq) : null;
            const locked = isLocked(leg);
            const position = active.indexOf(leg) + 1;
            const tag = STATUS_TAG[status];
            if (leg.removed) {
              return (
                <div key={leg.uid} className="flex flex-wrap items-center justify-between gap-2 rounded-[10px] border border-rose-100 bg-rose-50/40 px-3 py-2">
                  <span className="min-w-0 text-[12.5px]">
                    <span className={`mr-2 rounded-full px-2 py-px text-[10.5px] font-bold ${tag[1]}`}>{tag[0]}</span>
                    <s className="text-slate-500 decoration-slate-400">
                      {cap(old.from_city)} → {cap(old.to_city)} · {formatWeekdayDate(old.travel_date)} · {MODE_NAME[old.mode]}
                    </s>
                    {old.ticket ? <span className="ml-2 text-[11.5px] font-semibold text-amber-800">Its ticket{old.ticket.pnr ? ` (PNR ${old.ticket.pnr})` : ''} is cancelled once approved</span> : null}
                  </span>
                  <button type="button" onClick={() => undoLeg(leg)} className="inline-flex items-center gap-1 text-[11.5px] font-bold text-brand hover:underline">
                    <Undo2 size={12} /> Keep this leg
                  </button>
                </div>
              );
            }
            if (locked) {
              return (
                <div key={leg.uid} className="flex flex-wrap items-center gap-2 rounded-[10px] border border-slate-200 bg-slate-50 px-3 py-2 text-[12.5px] text-slate-600">
                  <Lock size={12} className="flex-none text-slate-400" />
                  <b className="text-slate-700">
                    {cap(leg.from_city)} → {cap(leg.to_city)}
                  </b>
                  · {formatWeekdayDate(leg.travel_date)} · {MODE_NAME[leg.mode]}
                  <span className="text-[11.5px] text-slate-500">· already travelled, so it stays</span>
                </div>
              );
            }
            const err = (field) => showErrors && !String(leg[field] || '').trim();
            return (
              <div key={leg.uid} className={`rounded-[10px] border bg-white px-2.5 py-2 ${status === 'same' ? 'border-slate-200' : 'border-brand/30'}`}>
                <div className={`grid grid-cols-[26px_minmax(0,1fr)_minmax(0,1fr)_28px] items-center gap-2 ${grid}`}>
                  <span className="grid h-6 w-6 place-items-center rounded-full bg-brand/10 text-[11px] font-extrabold text-brand">{position}</span>
                  <select
                    aria-label={`Leg ${position} mode`}
                    className={`${FIELD} col-span-2 sm:col-span-1`}
                    value={leg.mode}
                    onChange={(e) => update(leg.uid, { mode: e.target.value })}
                  >
                    {MODES.map((m) => (
                      <option key={m.value} value={m.value}>
                        {m.label}
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    aria-label={`Remove leg ${position}`}
                    title={active.length < 2 ? 'Keep at least one leg — the Travel Desk cancels whole trips' : 'Remove this leg'}
                    disabled={active.length < 2}
                    onClick={() => removeLeg(leg)}
                    className="col-start-4 row-start-1 grid h-7 w-7 place-items-center rounded-lg text-slate-400 hover:bg-slate-100 hover:text-rose-600 disabled:opacity-30 sm:col-start-6"
                  >
                    <X size={14} />
                  </button>
                  <input
                    aria-label={`Leg ${position} from`}
                    placeholder="From"
                    className={`${FIELD} sm:col-start-3 sm:row-start-1 ${err('from_city') ? 'border-rose-300' : ''}`}
                    value={leg.from_city}
                    list={`change-cities-${request.id}`}
                    {...cityProps(leg.uid, 'from_city')}
                  />
                  <input
                    aria-label={`Leg ${position} to`}
                    placeholder="To"
                    className={`${FIELD} col-span-2 sm:col-span-1 sm:col-start-4 sm:row-start-1 ${err('to_city') ? 'border-rose-300' : ''}`}
                    value={leg.to_city}
                    list={`change-cities-${request.id}`}
                    {...cityProps(leg.uid, 'to_city')}
                  />
                  <DateInput
                    aria-label={`Leg ${position} date`}
                    className={`${FIELD} col-span-3 sm:col-span-1 sm:col-start-5 sm:row-start-1`}
                    min={(!reopened && today) || undefined}
                    value={leg.travel_date}
                    onChange={(e) => update(leg.uid, { travel_date: e.target.value })}
                  />
                  <LegBookerSwitch
                    label={`Who books leg ${position}`}
                    value={leg.booked_by}
                    onChange={(v) => update(leg.uid, { booked_by: v })}
                    className="col-span-3 col-start-2 justify-self-start sm:col-span-4 sm:col-start-2 sm:row-start-2"
                  />
                </div>
                {tag || old?.ticket ? (
                  <div className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 pl-[34px] text-[11.5px]">
                    {tag ? <span className={`rounded-full px-2 py-px text-[10.5px] font-bold ${tag[1]}`}>{tag[0]}</span> : null}
                    {status === 'replaced' && old ? (
                      <span className="text-slate-600">
                        Was {cap(old.from_city)} → {cap(old.to_city)} · {formatWeekdayDate(old.travel_date)} · {MODE_NAME[old.mode]}, booked by{' '}
                        {old.booked_by === SELF ? 'you' : 'the company'}
                      </span>
                    ) : status === 'changed' && old ? (
                      <span className="text-slate-600">
                        Was {cap(old.from_city)} → {cap(old.to_city)} · {formatWeekdayDate(old.travel_date)}
                      </span>
                    ) : null}
                    {old?.ticket ? (
                      <span className={status === 'same' ? 'text-slate-500' : 'font-semibold text-amber-800'}>
                        {status === 'same'
                          ? `Ticket booked${old.ticket.pnr ? ` · PNR ${old.ticket.pnr}` : ''}`
                          : status === 'changed'
                            ? `Its ticket${old.ticket.pnr ? ` (PNR ${old.ticket.pnr})` : ''} is rescheduled once approved`
                            : `Its ticket${old.ticket.pnr ? ` (PNR ${old.ticket.pnr})` : ''} is cancelled once approved`}
                      </span>
                    ) : null}
                  </div>
                ) : null}
              </div>
            );
          })}
          {active.length < 12 ? (
            <button
              type="button"
              onClick={addLeg}
              className="inline-flex items-center gap-1 rounded-[9px] border border-dashed border-brand/40 bg-white px-2.5 py-1.5 text-xs font-bold text-brand hover:bg-brand/5"
            >
              <Plus size={13} /> Add a leg
            </button>
          ) : null}
          <datalist id={`change-cities-${request.id}`}>
            {cities.map((c) => (
              <option key={c} value={c} />
            ))}
          </datalist>
        </section>

        {companyLegs.length ? (
          <section className="space-y-2">
            {unchangedCompany.length ? (
              <div className="space-y-1.5">
                <p className={EYEBROW}>Choice of travel</p>
                {unchangedCompany.map((leg) => (
                  <div key={leg.uid} className="flex flex-wrap items-center justify-between gap-2 rounded-[10px] border border-slate-200 bg-white px-3 py-2 text-xs">
                    <span className="min-w-0 text-slate-700">
                      <b className="text-ink">
                        {active.length > 1 ? `Leg ${active.indexOf(leg) + 1} · ` : ''}
                        {cap(leg.from_city)} → {cap(leg.to_city)}
                      </b>{' '}
                      · {MODE_NAME[leg.mode]}: {pickSummary(effective[segKey(leg)])}
                    </span>
                    {isLocked(leg) ? null : (
                      <button type="button" className="text-xs font-bold text-brand hover:underline" onClick={() => setChangingPick((prev) => new Set(prev).add(leg.uid))}>
                        Change
                      </button>
                    )}
                  </div>
                ))}
              </div>
            ) : null}
            {pickable.length ? (
              <LegPicker segments={pickable.map(seg)} picks={effective} onChange={setPicks} showErrors={showErrors} paused={editingCity} />
            ) : null}
          </section>
        ) : null}

        <section>
          <label htmlFor={`change-reason-${request.id}`} className="mb-[5px] block text-xs font-bold text-slate-700">
            Why does the trip need to change? <span className="font-normal text-slate-500">(your approvers see this)</span>
          </label>
          <textarea
            id={`change-reason-${request.id}`}
            className={`field w-full ${showErrors && reason.trim().length < REASON_MIN ? 'border-rose-300' : ''}`}
            rows={3}
            maxLength={REASON_MAX}
            value={reason}
            placeholder="e.g. The client meeting moved to Thursday"
            onChange={(e) => setReason(e.target.value)}
          />
        </section>
      </div>
    );
  }

  const ready = form && form.can_change && !loadError;
  return createPortal(
    <div className="fixed inset-0 z-[100] grid place-items-center bg-slate-900/60 p-4 backdrop-blur-sm">
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="change-trip-title"
        className="flex max-h-[92vh] w-full max-w-[820px] flex-col overflow-hidden rounded-[18px] bg-white shadow-2xl animate-in fade-in zoom-in-95 duration-200"
      >
        <div className="flex shrink-0 items-start gap-3 border-b border-slate-100 px-4 pb-4 pt-[18px] sm:px-[22px]">
          <span className="flex h-10 w-10 flex-none items-center justify-center rounded-xl bg-brand/10 text-brand">
            <PencilLine size={19} />
          </span>
          <div className="min-w-0 flex-1">
            <h2 id="change-trip-title" className="text-[17px] font-extrabold leading-tight text-ink">
              {step === 'review' ? 'Check your change' : 'Request a change'}
              {ref ? <span className="ml-2 font-mono text-[12px] font-semibold text-slate-400">{ref}</span> : null}
            </h2>
            <p className="mt-1 text-[12.5px] leading-relaxed text-slate-500">
              {step === 'review'
                ? 'This is what changes. Send it for approval, or go back to edit it.'
                : 'Your approvers decide on it as they would a travel request.'}
            </p>
          </div>
          <button
            type="button"
            aria-label="Close"
            onClick={onClose}
            disabled={busy}
            className="-mr-1.5 rounded-lg p-1.5 text-slate-400 transition-colors hover:bg-slate-100 hover:text-slate-600 disabled:opacity-50"
          >
            <X size={18} />
          </button>
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto bg-slate-50/70 px-4 py-4 sm:px-[22px]">{body}</div>

        <div className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-t border-slate-100 bg-white px-4 py-3 sm:px-[22px]">
          <p role={error ? 'alert' : undefined} className="min-w-0 flex-1 text-[12px] font-semibold text-rose-700">
            {error}
          </p>
          <div className="flex w-full gap-2 sm:w-auto">
            {step === 'review' ? (
              <>
                <button type="button" className="btn-secondary inline-flex flex-1 items-center justify-center gap-1.5 sm:flex-none" onClick={() => setStep('edit')} disabled={busy}>
                  <ArrowLeft size={14} /> Edit
                </button>
                <button type="button" className="btn-primary inline-flex flex-[2] items-center justify-center gap-1.5 sm:flex-none" onClick={submit} disabled={busy}>
                  {busy ? <Loader2 size={15} className="animate-spin" /> : <Check size={15} />}
                  {busy ? 'Sending…' : 'Send for approval'}
                </button>
              </>
            ) : (
              <>
                <button type="button" className="btn-secondary flex-1 sm:flex-none" onClick={onClose} disabled={busy}>
                  {ready ? 'Cancel' : 'Close'}
                </button>
                {ready ? (
                  <button type="button" className="btn-primary flex-[2] sm:flex-none" onClick={review}>
                    Review change
                  </button>
                ) : null}
              </>
            )}
          </div>
        </div>
      </div>
    </div>,
    document.body,
  );
}
