import { ArrowLeftRight, Lock, PencilLine, Plus, X } from 'lucide-react';
import { useCallback, useEffect, useMemo, useState } from 'react';

import { adminApi } from '../../services/adminApi';
import { hasPermission } from '../../services/permissions';
import { reimbursementApi } from '../../services/reimbursementApi';
import { useAuthStore } from '../../store/authStore';
import { formatWeekdayDate } from '../../utils/formatters';
import LegPicker, { pickDone, segmentComplete, shiftJourney } from '../travel/LegPicker';
import { ID_TYPES, MealChoice } from '../travel/TravellerId';
import { EYEBROW, FIELD, LABEL, MODES, SegButtons } from '../travel/TravelRequestFormParts';
import { busTypesText, journeyLines, MODE_NAME, pickedOptions } from '../travel/travelRequestView';
import DateInput from '../ui/DateInput';
import { ChangeList, EditHistory, REASON_MIN, ReasonAndProof, apiError } from './AdminEditParts';

/*
 * For whoever may edit requests (IT Admin by default, edit_requests): on an opened trip in All
 * Requests, change someone's travel request until it's fully booked (admin_edit_service on the
 * server). The request keeps its status and approval route, and nobody is emailed: the traveller
 * gets a notification in Travora, and the travel agent's and the admins' links list the change.
 *
 * While nothing is booked, who books it can be switched either way, and the admins then get one
 * email about it. To self booking: the agent's link says the booking for that traveller is no
 * longer valid, and the traveller books and uploads their own tickets. To company booking: every
 * leg needs its choice of travel, and an approved trip is then sent to the agent from the Travel
 * Desk (told in Travora). Booked legs are locked, and so is the trip's shape once a leg is booked.
 *
 * A reason is required; a proof (an image or PDF) is optional. Both go on Audit Logs; everyone
 * else sees "Edited by IT Admin with permission" and which fields changed.
 */

const EDITABLE = ['PENDING', 'PENDING_EXCEPTION', 'APPROVED', 'PARTIALLY_BOOKED'];
const TRIP_TYPES = [
  { value: 'ONE_WAY', label: 'One way' },
  { value: 'ROUND_TRIP', label: 'Round trip' },
  { value: 'MULTI_CITY', label: 'Multi-city' },
];
const BOOKED_BY = [
  { value: 'COMPANY', label: 'Company booking' },
  { value: 'SELF', label: 'Self booking' },
];
const TRAVEL_TYPES = [
  { value: 'NON_PROJECT', label: 'Non-project' },
  { value: 'PROJECT', label: 'Project' },
];
const AGENT_NAME = { FLIGHT: 'flight agent', TRAIN: 'train agent' };
const PICK_KEYS = ['choice', 'option', 'options', 'note', 'time_windows', 'bus_types', 'searched_at', 'leave_after', 'reach_by'];

const str = (v) => (v == null ? '' : String(v));
const norm = (v) => str(v).trim().toLowerCase();
const emptyLeg = (mode = 'FLIGHT', from = '') => ({ travel_mode: mode, from_city: from, to_city: '', travel_date: '', preferred_time: '' });
const optionText = (o) => (o.label && o.label !== o.value ? `${o.value} — ${o.label}` : o.value);

function valuesFrom(form) {
  return {
    booked_by: form.booked_by || 'COMPANY',
    trip_type: form.trip_type || 'ONE_WAY',
    travel_mode: form.travel_mode || 'FLIGHT',
    from_city: str(form.from_city),
    to_city: str(form.to_city),
    travel_date: str(form.travel_date),
    return_date: str(form.return_date),
    legs: (form.legs || []).map((l) => ({
      travel_mode: l.travel_mode || 'FLIGHT',
      from_city: str(l.from_city),
      to_city: str(l.to_city),
      travel_date: str(l.travel_date),
      preferred_time: str(l.preferred_time),
    })),
    purpose: str(form.purpose),
    travel_type: form.travel_type || 'NON_PROJECT',
    project_code: str(form.project_code),
    notes: str(form.notes),
    id_name: str(form.id_name),
    id_type: str(form.id_type),
    meal_preference: str(form.meal_preference),
    passport_number: str(form.passport_number),
    passport_expiry: str(form.passport_expiry),
  };
}

/** Each leg as LegPicker takes it, keyed by its place, mode, route and date. */
function segmentsOf(v, id) {
  const raw =
    v.trip_type === 'MULTI_CITY'
      ? v.legs.map((l) => ({ mode: l.travel_mode, from: l.from_city, to: l.to_city, date: l.travel_date }))
      : [
          { mode: v.travel_mode, from: v.from_city, to: v.to_city, date: v.travel_date },
          ...(v.trip_type === 'ROUND_TRIP' ? [{ mode: v.travel_mode, from: v.to_city, to: v.from_city, date: v.return_date }] : []),
        ];
  return raw.map((seg, i) => ({
    ...seg,
    seq: i + 1,
    index: i,
    count: raw.length,
    route: `${seg.mode}|${norm(seg.from)}|${norm(seg.to)}`,
    key: `edit${id}|${i}|${seg.mode}|${norm(seg.from)}|${norm(seg.to)}|${seg.date}`,
  }));
}

const onlyPick = (pick) => Object.fromEntries(PICK_KEYS.filter((k) => pick?.[k] !== undefined).map((k) => [k, pick[k]]));

/** "IndiGo 6E 6207, 09:30 (and 2 more)", "Leave after Wed, 23/12/2026, 7:00 pm · Reach by …", "Own choice: …" */
function pickSummary(pick) {
  if (!pick) return 'No choice made';
  const options = pickedOptions(pick);
  if (pick.choice === 'option' && options.length) {
    const first = options[0];
    const name = [first.name || first.operator, first.number].filter(Boolean).join(' ');
    const more = options.length > 1 ? ` (and ${options.length - 1} more)` : '';
    return `${name}${first.depart_time ? `, ${first.depart_time}` : ''}${more}`;
  }
  if (pick.choice === 'own') return `Own choice: ${pick.note || ''}`;
  const times = journeyLines(pick).join(' · ');
  if (pick.choice === 'bus') return [times, busTypesText(pick.bus_types)].filter(Boolean).join(' · ');
  return times || 'No choice made';
}

function useCitySuggestions(query) {
  const [options, setOptions] = useState([]);
  useEffect(() => {
    let cancelled = false;
    const t = setTimeout(async () => {
      if (!query.trim()) {
        setOptions([]);
        return;
      }
      try {
        const r = await reimbursementApi.travelCitySuggestions(query, 40);
        if (!cancelled) setOptions(r.data || []);
      } catch {
        if (!cancelled) setOptions([]);
      }
    }, 200);
    return () => {
      cancelled = true;
      clearTimeout(t);
    };
  }, [query]);
  return options;
}

function Locked({ children }) {
  return (
    <span className="inline-flex items-center gap-1 text-[11px] font-semibold text-slate-500">
      <Lock size={11} /> {children}
    </span>
  );
}

export default function TravelRequestEdit({ row, onEdited }) {
  const canEdit = useAuthStore((s) => hasPermission(s.profile?.permissions, 'edit_requests'));
  const myId = useAuthStore((s) => s.profile?.user_id ?? s.user?.id);
  const [open, setOpen] = useState(false);
  const shown = canEdit && row.kind === 'travel' && row.employeeUserId !== myId && EDITABLE.includes(row.status);
  if (!shown) return null;
  return (
    <section aria-label="Edit travel request" className="mt-3 overflow-hidden rounded-[14px] border border-indigo-200 bg-white">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        className="flex w-full flex-wrap items-center justify-between gap-2 px-4 py-3 text-left hover:bg-indigo-50/50"
      >
        <span className="text-[12.5px] text-slate-600">
          <b className="text-indigo-700">Edit travel request</b> · change it until it&apos;s booked; it keeps its approvals, and only a switch of who books it emails the admins
        </span>
        <span className="text-[12px] font-bold text-indigo-700">{open ? 'Hide' : 'Edit…'}</span>
      </button>
      {open ? <EditForm row={row} onEdited={onEdited} /> : null}
    </section>
  );
}

function EditForm({ row, onEdited }) {
  const [form, setForm] = useState(null);
  const [loadError, setLoadError] = useState('');
  const [values, setValues] = useState(null);
  const [picks, setPicks] = useState({});
  const [changingPick, setChangingPick] = useState(() => new Set());
  const [options, setOptions] = useState({ project_codes: [], trip_purposes: [] });
  const [cityQ, setCityQ] = useState('');
  const [editingCity, setEditingCity] = useState(false);
  const [reason, setReason] = useState('');
  const [proof, setProof] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [showErrors, setShowErrors] = useState(false);
  const [result, setResult] = useState(null);
  const cities = useCitySuggestions(cityQ);
  const search = useCallback((payload) => adminApi.travelEditSearch(row.id, payload), [row.id]);

  const start = useCallback((data) => {
    const v = valuesFrom(data);
    const segs = segmentsOf(v, data.id);
    const initial = {};
    (data.leg_picks || []).forEach((p) => {
      const seg = segs[(p.seq || 0) - 1];
      if (seg) initial[seg.key] = onlyPick(p);
    });
    setForm(data);
    setValues(v);
    setPicks(initial);
    setChangingPick(new Set());
    setShowErrors(false);
  }, []);

  const load = useCallback(async () => {
    setLoadError('');
    try {
      const res = await adminApi.travelEditForm(row.id);
      start(res.data);
    } catch (err) {
      setLoadError(apiError(err, 'Could not load the travel request'));
    }
  }, [row.id, start]);

  useEffect(() => {
    load();
    reimbursementApi
      .travelOptions()
      .then((r) => setOptions({ project_codes: r.data?.project_codes || [], trip_purposes: r.data?.trip_purposes || [] }))
      .catch(() => {});
  }, [load]);

  const original = useMemo(() => (form ? segmentsOf(valuesFrom(form), form.id) : []), [form]);
  const originalPicks = useMemo(() => {
    const out = {};
    (form?.leg_picks || []).forEach((p) => {
      if (original[(p.seq || 0) - 1]) out[original[p.seq - 1].key] = onlyPick(p);
    });
    return out;
  }, [form, original]);
  const segments = useMemo(() => (values && form ? segmentsOf(values, form.id) : []), [values, form]);
  const booked = useMemo(() => new Set(form?.booked_legs || []), [form]);
  const anyBooked = booked.size > 0;

  // Each leg's choice: what was picked for it here, else what it had (the whole choice when the
  // leg is unchanged; when only its date moved, times and bus types still hold but flights don't —
  // a train or bus leg's Leave after / Reach by move with it, by the same number of days).
  const effective = useMemo(() => {
    const out = {};
    segments.forEach((seg, i) => {
      if (picks[seg.key]) {
        out[seg.key] = picks[seg.key];
        return;
      }
      const same = original.find((o) => o.key.split('|').slice(2).join('|') === seg.key.split('|').slice(2).join('|'));
      if (same && originalPicks[same.key]) {
        out[seg.key] = originalPicks[same.key];
        return;
      }
      const similar = original.find((o) => o.route === seg.route) || (original[i]?.mode === seg.mode ? original[i] : null);
      const carried = similar ? originalPicks[similar.key] : null;
      if (carried && carried.choice !== 'option') out[seg.key] = shiftJourney(carried, similar.date, seg.date);
    });
    return out;
  }, [segments, picks, original, originalPicks]);

  if (loadError) {
    return (
      <div className="border-t border-indigo-100 bg-indigo-50/30 p-3">
        <p role="alert" className="text-xs text-rose-700">
          {loadError}
        </p>
      </div>
    );
  }
  if (!form || !values) {
    return <div className="border-t border-indigo-100 bg-indigo-50/30 p-3 text-xs text-slate-500">Loading the request…</div>;
  }

  const multi = values.trip_type === 'MULTI_CITY';
  const self = values.booked_by === 'SELF';
  const toSelf = form.booked_by !== 'SELF' && self;
  const toCompany = form.booked_by === 'SELF' && !self;
  const approved = form.status === 'APPROVED' || form.status === 'PARTIALLY_BOOKED';
  const who = form.employee_name || row.employee || 'The traveller';
  const set = (patch) => setValues((v) => ({ ...v, ...patch }));
  const updateLeg = (i, patch) => setValues((v) => ({ ...v, legs: v.legs.map((l, idx) => (idx === i ? { ...l, ...patch } : l)) }));
  const cityProps = (onValue) => ({
    onChange: (e) => {
      setCityQ(e.target.value);
      onValue(e.target.value);
    },
    onFocus: () => setEditingCity(true),
    onBlur: () => setEditingCity(false),
  });
  const setTripType = (type) => {
    setValues((v) => {
      if (type === v.trip_type) return v;
      if (type === 'MULTI_CITY' && !v.legs.length) {
        const legs = [{ ...emptyLeg(v.travel_mode, v.from_city), to_city: v.to_city, travel_date: v.travel_date }];
        if (v.trip_type === 'ROUND_TRIP') legs.push({ ...emptyLeg(v.travel_mode, v.to_city), to_city: v.from_city, travel_date: v.return_date });
        return { ...v, trip_type: type, legs };
      }
      if (v.trip_type === 'MULTI_CITY' && type !== 'MULTI_CITY' && !v.from_city && v.legs.length) {
        const first = v.legs[0];
        return { ...v, trip_type: type, travel_mode: first.travel_mode, from_city: first.from_city, to_city: first.to_city, travel_date: first.travel_date };
      }
      return { ...v, trip_type: type };
    });
  };

  // Legs whose choice is shown to change: a changed leg, one being re-chosen, or one without a choice.
  const isChanged = (seg, i) => seg.key !== original[i]?.key;
  const pickable = self ? [] : segments.filter((seg, i) => !booked.has(seg.seq) && (isChanged(seg, i) || changingPick.has(i) || !effective[seg.key]));
  const unchangedPicks = self ? [] : segments.filter((seg) => !pickable.includes(seg));

  const purposes = options.trip_purposes;
  const projects = options.project_codes;
  const missingPurpose = values.purpose && !purposes.some((o) => o.value === values.purpose);
  const missingProject = values.project_code && !projects.some((o) => o.value === values.project_code);

  const payload = () => ({
    booked_by: values.booked_by,
    trip_type: values.trip_type,
    travel_mode: multi ? values.legs[0]?.travel_mode || 'FLIGHT' : values.travel_mode,
    from_city: multi ? null : values.from_city.trim() || null,
    to_city: multi ? null : values.to_city.trim() || null,
    travel_date: multi ? null : values.travel_date || null,
    return_date: values.trip_type === 'ROUND_TRIP' ? values.return_date || null : null,
    legs: multi ? values.legs.map((l) => ({ ...l, from_city: l.from_city.trim(), to_city: l.to_city.trim(), preferred_time: l.preferred_time || null })) : [],
    leg_picks: self ? [] : segments.filter((seg) => effective[seg.key]).map((seg) => ({ ...effective[seg.key], seq: seg.seq })),
    purpose: values.purpose || null,
    travel_type: values.travel_type,
    project_code: values.travel_type === 'PROJECT' ? values.project_code || null : null,
    notes: values.notes.trim() || null,
    id_name: values.id_name.trim() || null,
    id_type: values.id_type || null,
    meal_preference: values.meal_preference || null,
    passport_number: values.passport_number.trim() || null,
    passport_expiry: values.passport_number.trim() && values.passport_expiry ? values.passport_expiry : null,
  });

  const submit = async () => {
    setError('');
    if (reason.trim().length < REASON_MIN) {
      setError('Write the reason for the change.');
      return;
    }
    if (pickable.some((seg) => !segmentComplete(seg) || !pickDone(effective[seg.key], seg))) {
      setShowErrors(true);
      setError('Fill in every leg and choose how to travel on the legs that changed.');
      return;
    }
    setBusy(true);
    try {
      const res = await adminApi.editTravelRequest(row.id, payload(), reason.trim(), proof);
      setResult(res.data);
      setReason('');
      setProof(null);
      await load();
      onEdited?.(res.data);
    } catch (err) {
      setError(apiError(err, 'Could not save the change. Try again.'));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-4 border-t border-indigo-100 bg-indigo-50/30 p-3">
      {result ? <SavedNote result={result} who={who} onClose={() => setResult(null)} /> : null}

      <p className="text-xs text-slate-600">
        Change anything below, then save with a reason. <b className="text-ink">{form.reference}</b> stays{' '}
        {form.status === 'PENDING' || form.status === 'PENDING_EXCEPTION' ? 'with its approvers where it is' : 'approved'}: its approvals and
        route don&apos;t change. {who} gets a notification in Travora listing the change; nobody is emailed, except the admins (once) if you switch who
        books it.
        {form.with_agents?.length ? ` The ${form.with_agents.join(' and ')}'s link${form.with_agents.length > 1 ? 's' : ''} and the admins' link show it too.` : ''}
      </p>

      {/* Who books */}
      <section className="space-y-2">
        <p className={EYEBROW}>Who books the tickets</p>
        {form.can_switch_booking ? (
          <SegButtons label="Who books the tickets" options={BOOKED_BY} value={values.booked_by} onChange={(v) => set({ booked_by: v })} />
        ) : (
          <p className="text-xs text-slate-700">
            <b>{form.booked_by === 'SELF' ? 'Self booking' : 'Company booking'}</b> · <Locked>Some tickets are booked, so who books it can&apos;t change</Locked>
          </p>
        )}
        {toSelf ? (
          <p className="rounded-lg border border-amber-200 bg-amber-50 px-2.5 py-2 text-xs text-amber-900">
            {approved
              ? `It stays approved and ${who} is asked in Travora to book and upload their own tickets.`
              : `Once it's approved, ${who} books and uploads their own tickets.`}{' '}
            {form.with_agents?.length
              ? `${form.with_agents.map((a, i) => `${i ? 'the' : 'The'} ${a}'s`).join(' and ')} link${form.with_agents.length > 1 ? 's' : ''} will say the booking for ${who} is no longer valid and stop taking bookings; the admins' link says the trip was changed to self booking.`
              : ''}{' '}
            The admins get one email about the switch.
          </p>
        ) : null}
        {toCompany ? (
          <p className="rounded-lg border border-sky-200 bg-sky-50 px-2.5 py-2 text-xs text-sky-900">
            {approved
              ? `It stays approved, and ${who} no longer books or uploads their own tickets. Choose how they travel on each leg below; once saved, the Travel Desk is asked in Travora to send it to the travel agent.`
              : `Choose how they travel on each leg below. Once it's approved, it goes to the travel agent instead of ${who} booking it.`}{' '}
            The admins get one email about the switch.
          </p>
        ) : null}
      </section>

      {/* The trip */}
      <section className="space-y-3">
        <p className={EYEBROW}>The trip</p>
        <div className="flex flex-wrap items-center gap-2.5">
          {anyBooked ? (
            <span className="text-xs text-slate-700">
              <b>{TRIP_TYPES.find((t) => t.value === values.trip_type)?.label}</b> <Locked>Legs are booked, so the trip type and legs stay</Locked>
            </span>
          ) : (
            <SegButtons label="Trip type" options={TRIP_TYPES} value={values.trip_type} onChange={setTripType} />
          )}
          {!multi && !anyBooked ? <SegButtons label="Travel mode" options={MODES} value={values.travel_mode} onChange={(v) => set({ travel_mode: v })} /> : null}
          {!multi && anyBooked ? <span className="text-xs font-semibold text-slate-700">{MODE_NAME[values.travel_mode]}</span> : null}
        </div>

        {!multi ? (
          <>
            <div className="grid grid-cols-[minmax(0,1fr)_32px_minmax(0,1fr)] items-end gap-2">
              <div>
                <label htmlFor={`edit-from-${row.id}`} className={LABEL}>
                  From
                </label>
                <input id={`edit-from-${row.id}`} className={FIELD} disabled={anyBooked} value={values.from_city} list={`edit-cities-${row.id}`} {...cityProps((v) => set({ from_city: v }))} />
              </div>
              <button
                type="button"
                aria-label="Swap from and to"
                title="Swap"
                disabled={anyBooked}
                className="grid h-[38px] w-8 place-items-center rounded-[10px] border border-slate-200 bg-white text-slate-500 hover:bg-slate-50 disabled:opacity-40"
                onClick={() => set({ from_city: values.to_city, to_city: values.from_city })}
              >
                <ArrowLeftRight size={15} />
              </button>
              <div>
                <label htmlFor={`edit-to-${row.id}`} className={LABEL}>
                  To
                </label>
                <input id={`edit-to-${row.id}`} className={FIELD} disabled={anyBooked} value={values.to_city} list={`edit-cities-${row.id}`} {...cityProps((v) => set({ to_city: v }))} />
              </div>
            </div>
            <div className="grid gap-3 sm:grid-cols-2">
              <div>
                <label htmlFor={`edit-date-${row.id}`} className={LABEL}>
                  {values.trip_type === 'ROUND_TRIP' ? 'Going on' : 'Travel date'} {booked.has(1) ? <Locked>Booked</Locked> : null}
                </label>
                <DateInput id={`edit-date-${row.id}`} className={FIELD} disabled={booked.has(1)} value={values.travel_date} onChange={(e) => set({ travel_date: e.target.value })} />
              </div>
              {values.trip_type === 'ROUND_TRIP' ? (
                <div>
                  <label htmlFor={`edit-return-${row.id}`} className={LABEL}>
                    Coming back on {booked.has(2) ? <Locked>Booked</Locked> : null}
                  </label>
                  <DateInput
                    id={`edit-return-${row.id}`}
                    className={FIELD}
                    disabled={booked.has(2)}
                    min={values.travel_date || undefined}
                    value={values.return_date}
                    onChange={(e) => set({ return_date: e.target.value })}
                  />
                </div>
              ) : null}
            </div>
          </>
        ) : (
          <div className="space-y-2">
            {values.legs.map((leg, i) => {
              const locked = booked.has(i + 1);
              return (
                <div key={i} className="grid grid-cols-[26px_minmax(0,1fr)_minmax(0,1fr)_28px] items-center gap-2 sm:grid-cols-[26px_118px_minmax(0,1fr)_minmax(0,1fr)_150px_28px]">
                  <span className="grid h-6 w-6 place-items-center rounded-full bg-brand/10 text-[11px] font-extrabold text-brand" title={locked ? 'Booked' : undefined}>
                    {locked ? <Lock size={11} /> : i + 1}
                  </span>
                  <select
                    aria-label={`Leg ${i + 1} mode`}
                    className={`${FIELD} col-span-2 sm:col-span-1`}
                    disabled={locked}
                    value={leg.travel_mode}
                    onChange={(e) => updateLeg(i, { travel_mode: e.target.value })}
                  >
                    {MODES.map((m) => (
                      <option key={m.value} value={m.value}>
                        {m.label}
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    aria-label={`Remove leg ${i + 1}`}
                    disabled={anyBooked || values.legs.length < 3}
                    onClick={() => setValues((v) => ({ ...v, legs: v.legs.filter((_, idx) => idx !== i) }))}
                    className="col-start-4 row-start-1 grid h-7 w-7 place-items-center rounded-lg text-slate-400 hover:bg-slate-100 hover:text-rose-600 disabled:opacity-30 sm:col-start-6"
                  >
                    <X size={14} />
                  </button>
                  <input
                    aria-label={`Leg ${i + 1} from`}
                    placeholder="From"
                    className={`${FIELD} sm:col-start-3 sm:row-start-1`}
                    disabled={locked}
                    value={leg.from_city}
                    list={`edit-cities-${row.id}`}
                    {...cityProps((v) => updateLeg(i, { from_city: v }))}
                  />
                  <input
                    aria-label={`Leg ${i + 1} to`}
                    placeholder="To"
                    className={`${FIELD} col-span-2 sm:col-span-1 sm:col-start-4 sm:row-start-1`}
                    disabled={locked}
                    value={leg.to_city}
                    list={`edit-cities-${row.id}`}
                    {...cityProps((v) => updateLeg(i, { to_city: v }))}
                  />
                  <DateInput
                    aria-label={`Leg ${i + 1} date`}
                    className={`${FIELD} col-span-3 sm:col-span-1 sm:col-start-5 sm:row-start-1`}
                    disabled={locked}
                    value={leg.travel_date}
                    onChange={(e) => updateLeg(i, { travel_date: e.target.value })}
                  />
                </div>
              );
            })}
            {!anyBooked ? (
              <button
                type="button"
                onClick={() => setValues((v) => ({ ...v, legs: [...v.legs, emptyLeg('FLIGHT', v.legs[v.legs.length - 1]?.to_city || '')] }))}
                className="inline-flex items-center gap-1 rounded-[9px] border border-dashed border-brand/40 bg-white px-2.5 py-1.5 text-xs font-bold text-brand hover:bg-brand/5"
              >
                <Plus size={13} /> Add a leg
              </button>
            ) : null}
          </div>
        )}
        <datalist id={`edit-cities-${row.id}`}>
          {cities.map((c) => (
            <option key={c} value={c} />
          ))}
        </datalist>
        <p className="text-[11px] text-slate-500">Past dates are allowed here, to correct a trip that has already started; the dates still have to be in order.</p>
      </section>

      {/* Choice of travel */}
      {!self && segments.length ? (
        <section className="space-y-2">
          {unchangedPicks.length ? (
            <div className="space-y-1.5">
              <p className={EYEBROW}>Choice of travel</p>
              {unchangedPicks.map((seg) => (
                <div key={seg.key} className="flex flex-wrap items-center justify-between gap-2 rounded-[10px] border border-slate-200 bg-white px-3 py-2 text-xs">
                  <span className="min-w-0 text-slate-700">
                    <b className="text-ink">
                      {seg.count > 1 ? `Leg ${seg.seq} · ` : ''}
                      {seg.from} → {seg.to}
                    </b>{' '}
                    · {formatWeekdayDate(seg.date) || seg.date} · {MODE_NAME[seg.mode]}: {pickSummary(effective[seg.key])}
                  </span>
                  {booked.has(seg.seq) ? (
                    <Locked>Booked</Locked>
                  ) : (
                    <button
                      type="button"
                      className="text-xs font-bold text-brand hover:underline"
                      onClick={() => setChangingPick((prev) => new Set(prev).add(seg.index))}
                    >
                      Change
                    </button>
                  )}
                </div>
              ))}
            </div>
          ) : null}
          {pickable.length ? (
            <LegPicker segments={pickable} picks={effective} onChange={setPicks} showErrors={showErrors} paused={editingCity} search={search} />
          ) : null}
        </section>
      ) : null}

      {/* Why */}
      <section className="space-y-3">
        <p className={EYEBROW}>Why they&apos;re travelling</p>
        <div className="grid gap-3 sm:grid-cols-2">
          <div>
            <label htmlFor={`edit-purpose-${row.id}`} className={LABEL}>
              Purpose
            </label>
            <select id={`edit-purpose-${row.id}`} className={FIELD} value={values.purpose} onChange={(e) => set({ purpose: e.target.value })}>
              <option value="">Select trip purpose</option>
              {missingPurpose ? <option value={values.purpose}>{values.purpose} (no longer offered)</option> : null}
              {purposes.map((o) => (
                <option key={o.id} value={o.value}>
                  {optionText(o)}
                </option>
              ))}
            </select>
          </div>
          <div>
            <span className={LABEL}>Travel type</span>
            <SegButtons label="Travel type" options={TRAVEL_TYPES} value={values.travel_type} onChange={(v) => set({ travel_type: v, project_code: v === 'PROJECT' ? values.project_code : '' })} stretch />
          </div>
        </div>
        {values.travel_type === 'PROJECT' ? (
          <div>
            <label htmlFor={`edit-project-${row.id}`} className={LABEL}>
              Project code
            </label>
            <select id={`edit-project-${row.id}`} className={FIELD} value={values.project_code} onChange={(e) => set({ project_code: e.target.value })}>
              <option value="">Select project code</option>
              {missingProject ? <option value={values.project_code}>{values.project_code} (no longer offered)</option> : null}
              {projects.map((o) => (
                <option key={o.id} value={o.value}>
                  {optionText(o)}
                </option>
              ))}
            </select>
          </div>
        ) : null}
        <div>
          <label htmlFor={`edit-notes-${row.id}`} className={LABEL}>
            Notes
          </label>
          <textarea id={`edit-notes-${row.id}`} className="field w-full" rows={2} maxLength={4000} value={values.notes} onChange={(e) => set({ notes: e.target.value })} />
        </div>
      </section>

      {/* Traveller */}
      <section className="space-y-3">
        <p className={EYEBROW}>Traveller</p>
        <div className="grid gap-3 sm:grid-cols-2">
          <div>
            <label htmlFor={`edit-idname-${row.id}`} className={LABEL}>
              Name as per ID
            </label>
            <input id={`edit-idname-${row.id}`} className={FIELD} maxLength={255} value={values.id_name} onChange={(e) => set({ id_name: e.target.value })} />
          </div>
          <div>
            <label htmlFor={`edit-idtype-${row.id}`} className={LABEL}>
              ID type
            </label>
            <select id={`edit-idtype-${row.id}`} className={FIELD} value={values.id_type} onChange={(e) => set({ id_type: e.target.value })}>
              <option value="">Select ID</option>
              {ID_TYPES.map(([code, text]) => (
                <option key={code} value={code}>
                  {text}
                </option>
              ))}
            </select>
          </div>
          <div>
            <span className={LABEL}>Meal preference</span>
            <MealChoice value={values.meal_preference} onChange={(v) => set({ meal_preference: v })} />
          </div>
          <div className="grid grid-cols-2 gap-2">
            <div>
              <label htmlFor={`edit-passport-${row.id}`} className={LABEL}>
                Passport no. <span className="font-normal text-slate-500">(optional)</span>
              </label>
              <input id={`edit-passport-${row.id}`} className={FIELD} maxLength={32} value={values.passport_number} onChange={(e) => set({ passport_number: e.target.value })} />
            </div>
            <div>
              <label htmlFor={`edit-passport-expiry-${row.id}`} className={LABEL}>
                Expires on
              </label>
              <DateInput
                id={`edit-passport-expiry-${row.id}`}
                className={FIELD}
                disabled={!values.passport_number.trim()}
                value={values.passport_expiry}
                onChange={(e) => set({ passport_expiry: e.target.value })}
              />
            </div>
          </div>
        </div>
      </section>

      <ReasonAndProof idPrefix={`edit-trip-${row.id}`} reason={reason} onReason={setReason} proof={proof} onProof={setProof} />
      {error ? (
        <p role="alert" className="text-xs font-semibold text-rose-700">
          {error}
        </p>
      ) : null}
      <div className="flex flex-wrap items-center gap-2">
        <button type="button" className="btn-primary inline-flex items-center gap-1.5" disabled={busy || reason.trim().length < REASON_MIN} onClick={submit}>
          <PencilLine size={14} />
          {busy ? 'Saving…' : `Save changes to ${form.reference}`}
        </button>
        <button type="button" className="btn-secondary" disabled={busy} onClick={() => start(form)}>
          Undo my changes
        </button>
      </div>

      <EditHistory edits={form.edits} />
    </div>
  );
}

function savedText(result) {
  const approved = result.status === 'APPROVED' || result.status === 'PARTIALLY_BOOKED';
  if (result.switched_to_self) {
    return approved
      ? ' It is now self booking: they have been asked to book and upload their tickets, and the agent’s link says the booking for them is no longer valid.'
      : ' It is now self booking: once it is approved, they book and upload their tickets.';
  }
  if (result.switched_to_company) {
    return approved
      ? ' It is now company booking: they no longer book their own tickets, and the Travel Desk has been asked in Travora to send it for booking.'
      : ' It is now company booking: once it is approved, it goes to the travel agent.';
  }
  return '';
}

function SavedNote({ result, who, onClose }) {
  const toSend = (result.send_to_agents || []).map((m) => AGENT_NAME[m] || 'travel agent');
  const switched = result.switched_to_self || result.switched_to_company;
  let emailed = ' Nobody was emailed.';
  if (switched) emailed = result.admins_emailed ? ' The admins were emailed about the switch; nobody else was.' : ' The email to the admins couldn’t be sent (check that admins have email addresses); nobody else was emailed.';
  return (
    <div role="status" className="rounded-[10px] border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-950">
      <div className="flex items-start justify-between gap-2">
        <p>
          <b>{result.reference} saved.</b> {who} has been told in Travora.{emailed}
          {savedText(result)}
        </p>
        <button type="button" aria-label="Close" className="text-emerald-700 hover:text-emerald-900" onClick={onClose}>
          <X size={14} />
        </button>
      </div>
      {toSend.length ? (
        <p className="mt-1 font-semibold text-amber-800">
          {result.switched_to_company
            ? `Next: send it to the ${toSend.join(' and ')} from the Travel Desk.`
            : `This trip now has a leg for the ${toSend.join(' and ')}, who doesn't have it yet: send it from the Travel Desk.`}
        </p>
      ) : null}
      <ChangeList changes={result.changes} />
    </div>
  );
}
