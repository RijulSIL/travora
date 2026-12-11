import { AlertTriangle, ReceiptIndianRupee, ShieldCheck, Wallet } from 'lucide-react';

import ClaimExceptionList from './ClaimExceptionList';
import { RelocationClaimPanel } from './ClaimRelocationSteps';
import VehicleTripsList from './VehicleTripsList';
import { formatDate } from '../../utils/formatters';

const POLICY_STYLES = {
  OK: 'bg-emerald-50 text-emerald-700 ring-emerald-600/20',
  SOFT_FLAG: 'bg-amber-50 text-amber-700 ring-amber-600/20',
  HARD_BLOCK: 'bg-red-50 text-red-700 ring-red-600/20',
};

export function PolicyPill({ status }) {
  const style = POLICY_STYLES[status] || POLICY_STYLES.OK;
  return (
    <span className={`inline-flex items-center rounded-full px-2 py-0.5 text-[10px] font-bold ring-1 ring-inset ${style}`}>
      {status === 'HARD_BLOCK' ? 'Hard Block' : status === 'SOFT_FLAG' ? 'Soft Flag' : 'OK'}
    </span>
  );
}

const inr = (n) => `₹${Number(n || 0).toLocaleString('en-IN')}`;

/**
 * A submitted claim's summary, as its approvers see it: base amount, tax and total payable, every
 * expense line with its policy check, the relocation behind a relocation claim, and its policy
 * exceptions. The claim review window's Summary tab, and Admin → Stuck items (with `showTrip`,
 * the trip and its tickets too, which the review window has its own tab for).
 *
 * `claim`: the claim detail (GET /claims/:id). `exceptions` / `awaitingExceptions`: from its
 * approval chain. `hideExceptions`: leave the exceptions out (Exception Requests shows them itself).
 */
/** A General Reimbursement's description and remarks, as the employee gave them on Submit. */
export function ClaimNotes({ claim }) {
  return (
    <div className="space-y-2.5 rounded-xl border border-line bg-slate-50/60 p-3.5">
      {claim.description ? (
        <div>
          <p className="text-[11px] font-bold uppercase tracking-wide text-slate-400">Purpose</p>
          <p className="mt-1 whitespace-pre-wrap break-words text-sm font-semibold text-slate-800">{claim.description}</p>
        </div>
      ) : null}
      {claim.remarks ? (
        <div>
          <p className="text-[11px] font-bold uppercase tracking-wide text-slate-400">Remarks</p>
          <p className="mt-1 whitespace-pre-wrap break-words text-sm text-slate-700">{claim.remarks}</p>
        </div>
      ) : null}
    </div>
  );
}

export default function ClaimSummaryDetails({
  claim,
  exceptions = [],
  awaitingExceptions = false,
  onPreviewEvidence,
  showTrip = false,
  hideExceptions = false,
}) {
  const gst = claim.compliance_report?.gst_summary || {};
  const baseAmount = Number(gst.taxable_value ?? gst.total_taxable_value ?? 0);
  const totalTax = Number(gst.cgst || 0) + Number(gst.sgst || 0) + Number(gst.igst || 0) + Number(gst.other_tax || 0);
  const totalPayable = baseAmount + totalTax;
  const linkedTrips = claim.linked_trips ?? [];
  const hasTripDetails = Boolean(claim.from_city || claim.destination_city || claim.departure_date || claim.trip_purpose);

  return (
    <div className="space-y-4">
      {claim.description || claim.remarks ? <ClaimNotes claim={claim} /> : null}
      <div className="grid gap-3 sm:grid-cols-2">
        <div className="flex items-start justify-between rounded-xl border border-line bg-slate-50/60 p-3.5">
          <div>
            <p className="text-[11px] font-bold uppercase tracking-wide text-slate-400">Total Base Amount</p>
            <p className="mt-1 font-mono text-lg font-bold text-ink">{inr(baseAmount)}</p>
          </div>
          <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-slate-200/70 text-slate-500">
            <ReceiptIndianRupee size={15} />
          </div>
        </div>
        <div className="flex items-start justify-between rounded-xl border border-line bg-slate-50/60 p-3.5">
          <div>
            <p className="text-[11px] font-bold uppercase tracking-wide text-slate-400">Total Tax</p>
            <p className="mt-1 font-mono text-lg font-bold text-ink">{inr(totalTax)}</p>
          </div>
          <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-slate-200/70 text-slate-500">
            <ReceiptIndianRupee size={15} />
          </div>
        </div>
      </div>
      <div className="flex items-start justify-between rounded-xl border border-brand/20 bg-brand/5 p-3.5">
        <div>
          <p className="text-[11px] font-bold uppercase tracking-wide text-brand/70">Total Payable</p>
          <p className="mt-1 font-mono text-lg font-bold text-brand">{inr(totalPayable)}</p>
        </div>
        <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-brand/15 text-brand">
          <Wallet size={15} />
        </div>
      </div>

      <div className="overflow-hidden rounded-xl border border-line">
        <div className="border-b border-line bg-slate-50/60 px-3.5 py-2.5">
          <h3 className="text-xs font-bold uppercase tracking-wide text-slate-500">Expense Breakdown</h3>
        </div>
        <div className="divide-y divide-line bg-white">
          {(claim.expenses || []).map((expense) => (
            <div key={expense.id} className="flex items-center justify-between px-3.5 py-2.5">
              <span className="text-sm font-medium text-slate-700">{expense.category_name}</span>
              <div className="flex items-center gap-2">
                <span className="font-mono text-sm text-ink">{inr(expense.amount)}</span>
                <PolicyPill status={expense.policy_status} />
              </div>
            </div>
          ))}
          {!(claim.expenses || []).length ? <p className="px-3.5 py-3 text-sm text-slate-500">No expense lines on this claim.</p> : null}
        </div>
      </div>

      {claim.vehicle_trips?.length ? (
        <div className="rounded-xl border border-line bg-white px-3.5 py-3">
          <VehicleTripsList trips={claim.vehicle_trips} headingClass="mb-1.5 text-xs font-bold uppercase tracking-wide text-slate-500" />
        </div>
      ) : null}

      {showTrip && (hasTripDetails || linkedTrips.length) ? (
        <div className="rounded-xl border border-line bg-slate-50/60 p-3.5">
          <p className="mb-2.5 text-[11px] font-bold uppercase tracking-wide text-slate-400">Trip Details</p>
          {hasTripDetails ? (
            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
              <div className="rounded-lg border border-line/60 bg-white px-3 py-2.5">
                <p className="text-[11px] text-slate-400">Route</p>
                <p className="mt-1 text-sm font-semibold text-slate-800">
                  {claim.from_city || '—'} → {claim.destination_city || '—'}
                </p>
              </div>
              <div className="rounded-lg border border-line/60 bg-white px-3 py-2.5">
                <p className="text-[11px] text-slate-400">Travel Dates</p>
                <p className="mt-1 text-sm font-semibold text-slate-800">
                  {claim.departure_date ? formatDate(claim.departure_date) : '—'}
                  {claim.return_date ? ` to ${formatDate(claim.return_date)}` : ''}
                </p>
              </div>
              <div className="rounded-lg border border-line/60 bg-white px-3 py-2.5">
                <p className="text-[11px] text-slate-400">Purpose</p>
                <p className="mt-1 text-sm font-semibold text-slate-800">{claim.trip_purpose || '—'}</p>
              </div>
            </div>
          ) : null}
          {claim.travel_type === 'PROJECT' ? (
            <p className="mt-2.5 text-[12.5px] text-slate-600">
              Project trip{claim.project_code ? <> · <b className="text-slate-800">{claim.project_code}</b></> : null}
            </p>
          ) : null}
          {linkedTrips.length ? (
            <ul className="mt-2.5 space-y-1.5">
              {linkedTrips.map((trip) => (
                <li key={trip.id} className="rounded-lg border border-line/60 bg-white px-3 py-2 text-sm font-medium text-slate-700">
                  {trip.from_city} → {trip.to_city} · {formatDate(trip.travel_date)}
                  {trip.reference_id ? <span className="text-slate-400"> · {trip.reference_id}</span> : null}
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}

      {claim.relocation ? <RelocationClaimPanel relocation={claim.relocation} onPreviewEvidence={onPreviewEvidence} /> : null}

      {hideExceptions ? null : exceptions.length ? (
        <div className="overflow-hidden rounded-xl border border-amber-200">
          <div className="flex items-center gap-2 border-b border-amber-200 bg-amber-50 px-3.5 py-2.5">
            <AlertTriangle size={14} className="shrink-0 text-amber-600" />
            <h3 className="text-xs font-bold uppercase tracking-wide text-amber-800">Policy exceptions ({exceptions.length})</h3>
          </div>
          {awaitingExceptions ? (
            <p className="border-b border-amber-100 bg-amber-50/40 px-3.5 py-2 text-[11px] font-medium text-amber-800">
              This claim goes to Finance once the last exception approver accepts every exception below.
            </p>
          ) : null}
          <ClaimExceptionList exceptions={exceptions} />
        </div>
      ) : (
        <div className="flex items-center gap-2 rounded-lg border border-emerald-200 bg-emerald-50 px-3.5 py-2.5 text-xs font-semibold text-emerald-700">
          <ShieldCheck size={14} className="shrink-0" />
          <span>No policy exceptions on this claim</span>
        </div>
      )}
    </div>
  );
}
