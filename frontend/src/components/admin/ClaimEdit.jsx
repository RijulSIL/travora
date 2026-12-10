import { FileText, PencilLine, Plus, Undo2, X } from 'lucide-react';
import { useCallback, useEffect, useMemo, useState } from 'react';

import { adminApi } from '../../services/adminApi';
import { hasPermission } from '../../services/permissions';
import { reimbursementApi } from '../../services/reimbursementApi';
import { useAuthStore } from '../../store/authStore';
import { formatDate } from '../../utils/formatters';
import { EYEBROW, FIELD, LABEL, SegButtons } from '../travel/TravelRequestFormParts';
import DateInput from '../ui/DateInput';
import VehicleTripsList from '../claims/VehicleTripsList';
import { ChangeList, EditHistory, REASON_MIN, ReasonAndProof, apiError } from './AdminEditParts';

/*
 * For whoever may edit requests (IT Admin by default, edit_requests): on a claim's page, change
 * someone's claim until it's paid (admin_edit_service on the server) — its details, which trip it's
 * for, its bills (remove one, add one of the employee's other reviewed bills, correct a bill's
 * vendor, number, date, amount or nights) and the expense category of each bill line.
 *
 * The claim keeps its status, approvals and exceptions: an amount over a limit raises no new
 * exception. Its expenses and total are worked out again from the bills, and an approved amount
 * above the new total comes down to it. Nobody is emailed; the employee gets a notification.
 *
 * A reason is required; a proof (an image or PDF) is optional. Both go on Audit Logs; everyone
 * else sees "Edited by IT Admin with permission" and which fields changed.
 */

const EDITABLE = new Set(['SUBMITTED', 'PENDING_EXCEPTION', 'IN_APPROVAL', 'ON_HOLD', 'SENT_BACK', 'READY_FOR_PAYMENT']);
const TRAVEL_TYPES = [
  { value: 'NON_PROJECT', label: 'Non-project' },
  { value: 'PROJECT', label: 'Project' },
];
const TRAVEL_DETAILS = ['trip_purpose', 'travel_type', 'project_code', 'office_location', 'from_city', 'destination_city', 'departure_date', 'return_date'];

const str = (v) => (v == null ? '' : String(v));
const inr = (value) => `₹${Number(value || 0).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const optionText = (o) => (o.label && o.label !== o.value ? `${o.value} — ${o.label}` : o.value);
const asNumber = (v) => {
  const n = Number(String(v ?? '').replace(/[,₹\s]/g, ''));
  return Number.isFinite(n) ? n : 0;
};

function billValues(bill) {
  return Object.fromEntries(Object.entries(bill.fields || {}).map(([k, v]) => [k, k === 'invoice_date' ? str(v).slice(0, 10) : str(v)]));
}

export default function ClaimEdit({ claim, onEdited }) {
  const canEdit = useAuthStore((s) => hasPermission(s.profile?.permissions, 'edit_requests'));
  const myId = useAuthStore((s) => s.profile?.user_id ?? s.user?.id);
  const [open, setOpen] = useState(false);
  if (!canEdit || !EDITABLE.has(claim.status) || claim.employee_user_id === myId) return null;
  return (
    <section aria-label="Edit claim" className="overflow-hidden rounded-[14px] border border-indigo-200 bg-white print:hidden">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        className="flex w-full flex-wrap items-center justify-between gap-2 px-4 py-3 text-left hover:bg-indigo-50/50"
      >
        <span className="text-[12.5px] text-slate-600">
          <b className="text-indigo-700">Edit claim</b> · change it until it&apos;s paid; it keeps its approvals and nobody is emailed
        </span>
        <span className="text-[12px] font-bold text-indigo-700">{open ? 'Hide' : 'Edit…'}</span>
      </button>
      {open ? <EditForm claimId={claim.id} onEdited={onEdited} /> : null}
    </section>
  );
}

function EditForm({ claimId, onEdited }) {
  const [form, setForm] = useState(null);
  const [loadError, setLoadError] = useState('');
  const [details, setDetails] = useState({});
  const [tripKey, setTripKey] = useState('');
  const [billIds, setBillIds] = useState([]);
  const [fields, setFields] = useState({});
  const [lineCats, setLineCats] = useState({});
  const [options, setOptions] = useState({ project_codes: [], trip_purposes: [] });
  const [reason, setReason] = useState('');
  const [proof, setProof] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState(null);

  const start = useCallback((data) => {
    setForm(data);
    setDetails(Object.fromEntries(Object.entries(data.details || {}).map(([k, v]) => [k, k.endsWith('_date') ? str(v).slice(0, 10) : str(v)])));
    setTripKey((data.trips || []).find((t) => t.linked)?.key || '');
    setBillIds((data.bills || []).map((b) => b.id));
    const all = [...(data.bills || []), ...(data.spare_bills || [])];
    setFields(Object.fromEntries(all.map((b) => [b.id, billValues(b)])));
    setLineCats(Object.fromEntries(all.flatMap((b) => b.lines.map((l) => [l.id, l.category_id ?? '']))));
  }, []);

  const load = useCallback(async () => {
    setLoadError('');
    try {
      const res = await adminApi.claimEditForm(claimId);
      start(res.data);
    } catch (err) {
      setLoadError(apiError(err, 'Could not load the claim'));
    }
  }, [claimId, start]);

  useEffect(() => {
    load();
    reimbursementApi
      .travelOptions()
      .then((r) => setOptions({ project_codes: r.data?.project_codes || [], trip_purposes: r.data?.trip_purposes || [] }))
      .catch(() => {});
  }, [load]);

  const billsById = useMemo(() => {
    const out = {};
    [...(form?.bills || []), ...(form?.spare_bills || [])].forEach((b) => {
      out[b.id] = b;
    });
    return out;
  }, [form]);

  if (loadError) {
    return (
      <div className="border-t border-indigo-100 bg-indigo-50/30 p-3">
        <p role="alert" className="text-xs text-rose-700">
          {loadError}
        </p>
      </div>
    );
  }
  if (!form) return <div className="border-t border-indigo-100 bg-indigo-50/30 p-3 text-xs text-slate-500">Loading the claim…</div>;

  const travel = form.category === 'TRAVEL';
  const general = form.category === 'GENERAL';
  const originalIds = new Set((form.bills || []).map((b) => b.id));
  const kept = billIds.map((id) => billsById[id]).filter(Boolean);
  const spare = (form.spare_bills || []).filter((b) => !billIds.includes(b.id));
  const removed = (form.bills || []).filter((b) => !billIds.includes(b.id));
  const setDetail = (patch) => setDetails((d) => ({ ...d, ...patch }));
  const setField = (billId, key, value) => setFields((f) => ({ ...f, [billId]: { ...f[billId], [key]: value } }));
  // Trips without a bill aren't edited here, but they count toward the claim (and can be all it has).
  const vehicleTrips = form.vehicle_trips || [];
  const vehicleTotal = vehicleTrips.reduce((sum, t) => sum + asNumber(t.amount), 0);
  const estimate = kept.reduce((sum, b) => sum + asNumber(fields[b.id]?.[b.amount_key]), 0) + vehicleTotal;
  const purposes = options.trip_purposes;
  const projects = options.project_codes;
  const missingPurpose = details.trip_purpose && !purposes.some((o) => o.value === details.trip_purpose);
  const missingProject = details.project_code && !projects.some((o) => o.value === details.project_code);

  const payload = () => {
    const out = { invoice_ids: billIds, trip_ids: [], invoices: [] };
    if (travel) {
      TRAVEL_DETAILS.forEach((k) => {
        out[k] = details[k] ? details[k] : null;
      });
      if (details.travel_type !== 'PROJECT') out.project_code = null;
      out.trip_ids = (form.trips || []).find((t) => t.key === tripKey)?.trip_ids || [];
    } else if (general) {
      out.description = details.description || '';
      out.remarks = details.remarks || '';
    }
    kept.forEach((bill) => {
      const before = billValues(bill);
      const now = fields[bill.id] || {};
      const changedFields = Object.fromEntries(Object.keys(now).filter((k) => str(now[k]).trim() !== str(before[k]).trim()).map((k) => [k, now[k] === '' ? null : now[k]]));
      const changedCats = Object.fromEntries(
        bill.lines.filter((l) => String(lineCats[l.id] ?? '') !== String(l.category_id ?? '')).map((l) => [l.id, lineCats[l.id] === '' ? null : Number(lineCats[l.id])]),
      );
      if (Object.keys(changedFields).length || Object.keys(changedCats).length) {
        out.invoices.push({ invoice_id: bill.id, fields: changedFields, line_categories: changedCats });
      }
    });
    return out;
  };

  const submit = async () => {
    setError('');
    if (reason.trim().length < REASON_MIN) {
      setError('Write the reason for the change.');
      return;
    }
    if (!billIds.length) {
      setError('A claim needs at least one bill.');
      return;
    }
    setBusy(true);
    try {
      const res = await adminApi.editClaim(claimId, payload(), reason.trim(), proof);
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

  const who = form.employee_name || 'The employee';
  return (
    <div className="space-y-4 border-t border-indigo-100 bg-indigo-50/30 p-3">
      {result ? (
        <div role="status" className="rounded-[10px] border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-950">
          <div className="flex items-start justify-between gap-2">
            <p>
              <b>{form.reference} saved.</b> {who} has been told in Travora; nobody was emailed.
            </p>
            <button type="button" aria-label="Close" className="text-emerald-700 hover:text-emerald-900" onClick={() => setResult(null)}>
              <X size={14} />
            </button>
          </div>
          <ChangeList changes={result.changes} />
        </div>
      ) : null}

      <p className="text-xs text-slate-600">
        Change anything below, then save with a reason. <b className="text-ink">{form.reference}</b> keeps its status, approvals and exceptions: an
        amount over a limit doesn&apos;t raise a new exception. Its total is worked out again from the bills
        {form.approved_amount != null ? `, and if it ends up below the approved ${inr(form.approved_amount)}, the approved amount comes down to it` : ''}.{' '}
        {who} gets a notification in Travora listing the change; nobody is emailed.
      </p>

      {travel ? (
        <section className="space-y-3">
          <p className={EYEBROW}>The trip</p>
          <div>
            <label htmlFor={`claim-edit-trip-${claimId}`} className={LABEL}>
              Linked trip
            </label>
            <select id={`claim-edit-trip-${claimId}`} className={FIELD} value={tripKey} onChange={(e) => setTripKey(e.target.value)}>
              <option value="">No trip linked</option>
              {(form.trips || []).map((t) => (
                <option key={t.key} value={t.key}>
                  {t.label}
                </option>
              ))}
            </select>
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <label htmlFor={`claim-edit-purpose-${claimId}`} className={LABEL}>
                Trip purpose
              </label>
              <select id={`claim-edit-purpose-${claimId}`} className={FIELD} value={details.trip_purpose} onChange={(e) => setDetail({ trip_purpose: e.target.value })}>
                <option value="">Select trip purpose</option>
                {missingPurpose ? <option value={details.trip_purpose}>{details.trip_purpose} (no longer offered)</option> : null}
                {purposes.map((o) => (
                  <option key={o.id} value={o.value}>
                    {optionText(o)}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <span className={LABEL}>Travel type</span>
              <SegButtons label="Travel type" options={TRAVEL_TYPES} value={details.travel_type || 'NON_PROJECT'} onChange={(v) => setDetail({ travel_type: v })} stretch />
            </div>
            {details.travel_type === 'PROJECT' ? (
              <div>
                <label htmlFor={`claim-edit-project-${claimId}`} className={LABEL}>
                  Project code
                </label>
                <select id={`claim-edit-project-${claimId}`} className={FIELD} value={details.project_code} onChange={(e) => setDetail({ project_code: e.target.value })}>
                  <option value="">Select project code</option>
                  {missingProject ? <option value={details.project_code}>{details.project_code} (no longer offered)</option> : null}
                  {projects.map((o) => (
                    <option key={o.id} value={o.value}>
                      {optionText(o)}
                    </option>
                  ))}
                </select>
              </div>
            ) : null}
            <div>
              <label htmlFor={`claim-edit-office-${claimId}`} className={LABEL}>
                Office location
              </label>
              <input id={`claim-edit-office-${claimId}`} className={FIELD} maxLength={255} value={details.office_location} onChange={(e) => setDetail({ office_location: e.target.value })} />
            </div>
            <div>
              <label htmlFor={`claim-edit-from-${claimId}`} className={LABEL}>
                From city
              </label>
              <input id={`claim-edit-from-${claimId}`} className={FIELD} maxLength={128} value={details.from_city} onChange={(e) => setDetail({ from_city: e.target.value })} />
            </div>
            <div>
              <label htmlFor={`claim-edit-to-${claimId}`} className={LABEL}>
                Destination city
              </label>
              <input id={`claim-edit-to-${claimId}`} className={FIELD} maxLength={128} value={details.destination_city} onChange={(e) => setDetail({ destination_city: e.target.value })} />
            </div>
            <div>
              <label htmlFor={`claim-edit-dep-${claimId}`} className={LABEL}>
                Departure date
              </label>
              <DateInput id={`claim-edit-dep-${claimId}`} className={FIELD} value={details.departure_date} onChange={(e) => setDetail({ departure_date: e.target.value })} />
            </div>
            <div>
              <label htmlFor={`claim-edit-ret-${claimId}`} className={LABEL}>
                Return date
              </label>
              <DateInput
                id={`claim-edit-ret-${claimId}`}
                className={FIELD}
                min={details.departure_date || undefined}
                value={details.return_date}
                onChange={(e) => setDetail({ return_date: e.target.value })}
              />
            </div>
          </div>
        </section>
      ) : null}

      {general ? (
        <section className="space-y-3">
          <p className={EYEBROW}>The claim</p>
          <div>
            <label htmlFor={`claim-edit-desc-${claimId}`} className={LABEL}>
              Purpose
            </label>
            <textarea id={`claim-edit-desc-${claimId}`} className="field w-full" rows={2} value={details.description} onChange={(e) => setDetail({ description: e.target.value })} />
          </div>
          <div>
            <label htmlFor={`claim-edit-remarks-${claimId}`} className={LABEL}>
              Remarks
            </label>
            <textarea id={`claim-edit-remarks-${claimId}`} className="field w-full" rows={2} value={details.remarks} onChange={(e) => setDetail({ remarks: e.target.value })} />
          </div>
        </section>
      ) : null}

      {form.category === 'RELOCATION' ? (
        <p className="text-xs text-slate-600">A relocation claim&apos;s details come from its relocation request; its bills can be corrected here.</p>
      ) : null}

      {/* Bills */}
      <section className="space-y-2">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <p className={EYEBROW}>Bills</p>
          <span className="text-xs text-slate-600">
            Now {inr(form.total_claimed)} · about <b className="text-ink">{inr(estimate)}</b> with these bills
            {vehicleTrips.length ? ' and its travel without a bill' : ''}
          </span>
        </div>
        {kept.map((bill) => (
          <BillCard
            key={bill.id}
            bill={bill}
            values={fields[bill.id] || {}}
            onField={(key, value) => setField(bill.id, key, value)}
            lineCats={lineCats}
            onLineCat={(lineId, value) => setLineCats((c) => ({ ...c, [lineId]: value }))}
            categories={form.categories || []}
            added={!originalIds.has(bill.id)}
            canRemove={billIds.length > 1 || vehicleTrips.length > 0}
            onRemove={() => setBillIds((ids) => ids.filter((x) => x !== bill.id))}
          />
        ))}
        {removed.length ? (
          <div className="space-y-1">
            {removed.map((bill) => (
              <div key={bill.id} className="flex items-center justify-between gap-2 rounded-[10px] border border-dashed border-rose-200 bg-rose-50/50 px-3 py-1.5 text-xs">
                <span className="text-rose-800 line-through">{bill.filename}</span>
                <span className="flex items-center gap-2">
                  <span className="text-rose-700">Comes off the claim and goes back to {who}</span>
                  <button type="button" className="inline-flex items-center gap-1 font-bold text-brand hover:underline" onClick={() => setBillIds((ids) => [...ids, bill.id])}>
                    <Undo2 size={12} /> Keep
                  </button>
                </span>
              </div>
            ))}
          </div>
        ) : null}
        {vehicleTrips.length ? (
          <div className="rounded-[10px] border border-slate-200 bg-white px-3 py-2">
            <VehicleTripsList trips={vehicleTrips} headingClass="mb-1 text-xs font-bold text-slate-600" />
            <p className="mt-1 text-[11px] text-slate-500">As {who} entered them: they can&apos;t be changed here.</p>
          </div>
        ) : null}
        {spare.length ? (
          <details className="rounded-[10px] border border-slate-200 bg-white px-3 py-2 text-xs">
            <summary className="cursor-pointer font-bold text-slate-700">Add one of {who}&apos;s other bills ({spare.length})</summary>
            <ul className="mt-2 space-y-1">
              {spare.map((bill) => (
                <li key={bill.id} className="flex flex-wrap items-center justify-between gap-2">
                  <span className="min-w-0 text-slate-700">
                    <FileText size={12} className="mr-1 inline text-slate-400" />
                    <b className="text-ink">{bill.filename}</b> · {bill.fields.vendor_name || 'Unknown vendor'}
                    {bill.fields.invoice_date ? ` · ${formatDate(bill.fields.invoice_date)}` : ''} · {billAmountText(bill, bill.fields[bill.amount_key])}
                  </span>
                  <button type="button" className="inline-flex items-center gap-1 font-bold text-brand hover:underline" onClick={() => setBillIds((ids) => [...ids, bill.id])}>
                    <Plus size={12} /> Add
                  </button>
                </li>
              ))}
            </ul>
          </details>
        ) : (
          <p className="text-[11px] text-slate-500">{who} has no other reviewed bills that could be added.</p>
        )}
      </section>

      <ReasonAndProof idPrefix={`edit-claim-${claimId}`} reason={reason} onReason={setReason} proof={proof} onProof={setProof} />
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

function billAmountText(bill, value) {
  if (value == null || value === '') return 'no amount';
  if (bill.amount_key === 'grand_total' && bill.currency && bill.currency.toUpperCase() !== 'INR') {
    return `${bill.currency} ${asNumber(value).toLocaleString('en-IN', { minimumFractionDigits: 2 })}`;
  }
  return inr(asNumber(value));
}

function BillCard({ bill, values, onField, lineCats, onLineCat, categories, added, canRemove, onRemove }) {
  const foreign = bill.amount_key === 'grand_total_inr_estimate';
  const id = `bill-${bill.id}`;
  return (
    <div className={`rounded-[10px] border bg-white p-3 text-xs ${added ? 'border-emerald-300' : 'border-slate-200'}`}>
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <span className="min-w-0 truncate font-bold text-ink" title={bill.filename}>
          <FileText size={13} className="mr-1 inline text-slate-400" />
          {bill.filename}
          {added ? <span className="ml-1.5 rounded-full bg-emerald-100 px-1.5 py-0.5 text-[10.5px] font-bold text-emerald-800">Added</span> : null}
        </span>
        <button
          type="button"
          disabled={!canRemove}
          title={canRemove ? undefined : 'A claim needs at least one bill'}
          className="inline-flex items-center gap-1 font-bold text-rose-700 hover:underline disabled:opacity-40 disabled:hover:no-underline"
          onClick={onRemove}
        >
          <X size={12} /> {added ? 'Take off again' : 'Remove from claim'}
        </button>
      </div>
      <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-5">
        <div className="lg:col-span-2">
          <label htmlFor={`${id}-vendor`} className={LABEL}>
            Vendor
          </label>
          <input id={`${id}-vendor`} className={FIELD} maxLength={255} value={values.vendor_name || ''} onChange={(e) => onField('vendor_name', e.target.value)} />
        </div>
        <div>
          <label htmlFor={`${id}-number`} className={LABEL}>
            Invoice no.
          </label>
          <input id={`${id}-number`} className={FIELD} maxLength={255} value={values.invoice_number || ''} onChange={(e) => onField('invoice_number', e.target.value)} />
        </div>
        <div>
          <label htmlFor={`${id}-date`} className={LABEL}>
            Invoice date
          </label>
          <DateInput id={`${id}-date`} className={FIELD} value={values.invoice_date || ''} onChange={(e) => onField('invoice_date', e.target.value)} />
        </div>
        <div>
          <label htmlFor={`${id}-amount`} className={LABEL}>
            {foreign ? `Rupee amount (${bill.currency} bill)` : 'Total (₹)'}
          </label>
          <input id={`${id}-amount`} className={FIELD} inputMode="decimal" value={values[bill.amount_key] || ''} onChange={(e) => onField(bill.amount_key, e.target.value)} />
        </div>
        {bill.has_nights ? (
          <div>
            <label htmlFor={`${id}-nights`} className={LABEL}>
              Nights
            </label>
            <input id={`${id}-nights`} className={FIELD} inputMode="numeric" value={values.nights || ''} onChange={(e) => onField('nights', e.target.value)} />
          </div>
        ) : null}
      </div>
      {bill.lines.length ? (
        <div className="mt-2 space-y-1">
          <p className="text-[11px] font-bold text-slate-500">Items and their expense categories{bill.lines.length > 1 ? ' (amounts follow a corrected total)' : ''}</p>
          {bill.lines.map((line) => (
            <div key={line.id} className="grid items-center gap-2 sm:grid-cols-[minmax(0,1fr)_110px_minmax(0,220px)]">
              <span className="min-w-0 truncate text-slate-700" title={line.description || ''}>
                {line.description || 'Item'}
              </span>
              <span className="text-right font-mono tabular-nums text-slate-600">{inr(line.amount)}</span>
              <select
                aria-label={`Category of ${line.description || 'item'}`}
                className={`${FIELD} h-8`}
                value={lineCats[line.id] ?? ''}
                onChange={(e) => onLineCat(line.id, e.target.value)}
              >
                <option value="">No category</option>
                {line.category_id != null && !categories.some((c) => c.id === line.category_id) ? (
                  <option value={line.category_id}>{line.category_name} (not in this policy)</option>
                ) : null}
                {categories.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name}
                  </option>
                ))}
              </select>
            </div>
          ))}
        </div>
      ) : null}
    </div>
  );
}
