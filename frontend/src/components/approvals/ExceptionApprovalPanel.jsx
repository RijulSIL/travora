import { AlertTriangle, Bus, FileText, Plane, ReceiptIndianRupee, TrainFront, Undo2 } from 'lucide-react';
import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';

import {
  ApprovalDetailGrid,
  daysFromToday,
  DecisionBox,
  DetailColumn,
  FactGrid,
  firstName,
  Journey,
  NoticeBox,
  OutcomeBox,
  Quote,
  RouteTimeline,
  slaRemaining,
  waitingOnYou,
} from './ApprovalDetail';
import { bookingSentence, bookingTitle, splitBookers } from '../travel/bookingStep';
import TravelPicksSummary from '../travel/TravelPicksSummary';
import { ChangeDiffList } from '../travel/TripChangeHistory';
import TravellerId from '../travel/TravellerId';
import { EditedByAdminNote } from '../admin/AdminEditParts';
import ClaimInvoiceList from '../claims/ClaimInvoiceList';
import ClaimSummaryButton from '../claims/ClaimSummaryButton';
import ClaimSummaryDetails from '../claims/ClaimSummaryDetails';
import VehicleTripsList from '../claims/VehicleTripsList';
import ReimbursementCategoryBadge from '../ui/ReimbursementCategoryBadge';
import TicketPreviewDrawer from '../ui/TicketPreviewDrawer';
import { reimbursementApi } from '../../services/reimbursementApi';
import { describeExceptionType, formatDate, formatDatetime, formatExceptionType, formatRole } from '../../utils/formatters';

const MODE_ICONS = { FLIGHT: Plane, TRAIN: TrainFront, BUS: Bus };

const titleCase = (value) =>
  String(value || '')
    .split('_')
    .map((w) => w.charAt(0) + w.slice(1).toLowerCase())
    .join(' ');

// ₹26,878.40, not ₹26,878.4; whole amounts without paise (₹4,000).
export const money = (value) => {
  const amount = Number(value || 0);
  const paise = Number.isInteger(amount) ? 0 : 2;
  return `₹${amount.toLocaleString('en-IN', { minimumFractionDigits: paise, maximumFractionDigits: 2 })}`;
};

export const itemName = (item) => item.category_name || formatExceptionType(item.exception_type);

const DECISION_WORDS = { ACCEPTED: 'Accepted', REJECTED: 'Rejected', SENT_BACK: 'Sent back' };

export function exceptionRouteItems(row, { canDecide, decided, now }) {
  const decisions = row.decisions || [];
  const ended = row.status === 'REJECTED' || row.status === 'CANCELLED';
  let upcoming = 0;
  const items = [
    {
      key: 'requested',
      state: 'done',
      title: `Requested by ${row.employee || 'the employee'}`,
      sub: row.requested_on ? formatDatetime(row.requested_on) : null,
    },
  ];
  decisions.forEach((d, i) => {
    const title = `${formatRole(d.required_role)} review`;
    const key = `step-${i}`;
    const by = d.acted_by_name ? ` by ${d.acted_by_name}` : '';
    if (d.status === 'APPROVED') {
      items.push({
        key,
        state: 'done',
        title,
        sub: [`${row.itemized ? 'Accepted' : 'Approved'}${by}`, d.acted_at ? formatDatetime(d.acted_at) : null].filter(Boolean).join(' · '),
        detail: d.comment,
      });
    } else if (d.status === 'REJECTED') {
      items.push({ key, state: 'rejected', title, sub: `Rejected${by}`, detail: d.comment });
    } else if (d.status === 'SENT_BACK') {
      // Exceptions sent back to the employee: the claim comes back to this same step on resubmission.
      items.push({
        key,
        state: 'current',
        title,
        sub: `Sent back to ${firstName(row.employee)}${by} — comes back here once they resubmit`,
        detail: d.comment,
      });
    } else if (d.status === 'SLA_SKIPPED') {
      items.push({ key, state: 'skipped', title, sub: 'Passed on after the SLA was missed' });
    } else if (d.status === 'OVERRIDE_SKIPPED') {
      items.push({ key, state: 'skipped', title, sub: 'Skipped by an admin override', detail: d.comment });
    } else if (d.status === 'SKIPPED_ALREADY_APPROVED') {
      items.push({ key, state: 'skipped', title, sub: 'Skipped — the CEO already approved it earlier', detail: d.comment });
    } else if (d.status === 'PENDING' && !ended) {
      items.push({
        key,
        state: 'current',
        title,
        sub: canDecide && !decided ? waitingOnYou(slaRemaining(d.sla_deadline_at, now)) : `Waiting on ${formatRole(d.required_role)}`,
      });
    } else {
      upcoming += 1;
      items.push({ key, state: ended ? 'cancelled' : 'todo', title, sub: ended ? 'Not reached' : upcoming === 1 ? 'Next' : 'Then' });
    }
  });
  if (row.travel_change) {
    // A change to a booked or approved trip: the exception route is its whole approval.
    items.push({
      key: 'after',
      state: 'todo',
      title: `${row.travel_change.reference} made`,
      sub: ended ? 'Not reached: the trip stays as it was' : 'Once this exception is approved, the trip is changed and its bookers are told',
    });
  } else if (row.travel_request) {
    // The exception route is the trip's whole approval: approved, it goes straight out for booking.
    const tr = row.travel_request;
    const who = firstName(row.employee);
    const { companyModes, company, own } = splitBookers(tr.legs, tr.booked_by, tr.travel_mode);
    if (own) {
      items.push({
        key: 'self',
        state: ended ? 'cancelled' : 'todo',
        title: `Tickets from ${who}`,
        sub: ended
          ? 'Not reached'
          : company
            ? `${who} uploads the tickets for the ${own === 1 ? 'leg' : 'legs'} they book once this is approved`
            : `${who} uploads the tickets once this is approved, which books the trip`,
      });
    }
    if (company) {
      items.push({
        key: 'after',
        state: ended ? 'cancelled' : 'todo',
        title: bookingTitle(companyModes),
        sub: ended ? 'Not reached' : `Once this exception is approved, ${bookingSentence(companyModes)}`,
      });
    }
  } else if (row.claim_id) {
    items.push({
      key: 'after',
      state: 'todo',
      title: 'Finance payment',
      sub: ended
        ? 'Not reached'
        : row.itemized
          ? 'Once the last approver accepts every exception'
          : 'Once every exception on the claim is approved',
    });
  }
  return items;
}

/** Claimed vs cap for one exception. */
function AmountLine({ item }) {
  const over = item.cap_amount != null ? Number(item.claimed_amount || 0) - Number(item.cap_amount) : null;
  return (
    <div className="flex flex-wrap gap-x-2.5 gap-y-0.5 text-[11.5px] text-slate-500">
      <span>
        Claimed <b className="font-mono font-semibold tabular-nums text-ink">{money(item.claimed_amount)}</b>
      </span>
      {item.cap_amount != null ? (
        <span>
          Cap <b className="font-mono font-semibold tabular-nums text-ink">{money(item.cap_amount)}</b>
        </span>
      ) : null}
      {over > 0 ? <b className="font-mono font-semibold tabular-nums text-rose-700">{money(over)} over</b> : null}
    </div>
  );
}

/** Each step's decision on one exception, as a small chip with the approver's comment beside it. */
function ItemHistory({ item }) {
  const shown = (item.decisions || []).filter((d) => DECISION_WORDS[d.decision]);
  if (!shown.length) return null;
  return (
    <ul className="m-0 flex list-none flex-col gap-1 p-0">
      {shown.map((d, i) => (
        <li key={`${d.exception_approval_id}-${i}`} className="text-[11.5px] leading-snug">
          <span
            className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10.5px] font-bold ${
              d.decision === 'ACCEPTED' ? 'bg-emerald-50 text-emerald-700' : d.decision === 'REJECTED' ? 'bg-rose-50 text-rose-700' : 'bg-orange-50 text-orange-700'
            }`}
          >
            {DECISION_WORDS[d.decision]} · {d.decided_by_name || formatRole(d.required_role)}
          </span>
          {d.comment ? <span className="ml-1.5 break-words italic text-slate-600">&ldquo;{d.comment}&rdquo;</span> : null}
        </li>
      ))}
    </ul>
  );
}

/** One exception on a claim's request: what it is, claimed vs cap, the employee's reason. */
export function ExceptionItemCard({ item, name, children }) {
  return (
    <div className="space-y-1.5 rounded-[10px] border border-amber-200/80 bg-amber-50/50 px-3 py-2.5">
      <div className="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-0.5">
        <span className="flex min-w-0 items-center gap-1.5 text-[13px] font-bold text-amber-900">
          <AlertTriangle size={13} className="shrink-0" /> {itemName(item)}
        </span>
        <span className="text-[11px] font-semibold text-amber-800/80">{formatExceptionType(item.exception_type)}</span>
      </div>
      <AmountLine item={item} />
      {item.trips?.length ? (
        // A local taxi without a bill: the rides it covers, paid in cash.
        <ul className="m-0 list-none space-y-0.5 p-0 text-[12px] text-slate-600">
          {item.trips.map((ride, i) => (
            <li key={i} className="flex justify-between gap-2.5">
              <span className="min-w-0 break-words">
                {ride.from_place} → {ride.to_place}
              </span>
              <span className="shrink-0 font-mono tabular-nums">{money(ride.amount)}</span>
            </li>
          ))}
        </ul>
      ) : null}
      {item.reason ? (
        <p className="m-0 whitespace-pre-wrap break-words border-l-[3px] border-brand/30 py-0.5 pl-2.5 text-[12.5px] leading-relaxed text-slate-700">
          <span className="font-semibold text-slate-500">{name}: </span>
          {item.reason}
        </p>
      ) : null}
      <ItemHistory item={item} />
      {children}
    </div>
  );
}

const CLAIM_TABS = [
  { key: 'exceptions', label: 'Exceptions', icon: AlertTriangle },
  { key: 'claim', label: 'Claim summary', icon: FileText },
  { key: 'invoices', label: 'Invoices', icon: ReceiptIndianRupee },
];

/** The exceptions, the whole claim, or its bills: the claim review window's tabs, in the first column. */
function ClaimTabs({ value, onChange, counts }) {
  return (
    <div role="tablist" aria-label="Claim details" className="flex gap-1 rounded-xl bg-slate-100 p-1">
      {CLAIM_TABS.map(({ key, label, icon: Icon }) => (
        <button
          key={key}
          type="button"
          role="tab"
          aria-selected={value === key}
          onClick={() => onChange(key)}
          className={`flex min-w-0 flex-1 items-center justify-center gap-1.5 rounded-lg px-2 py-1.5 text-xs font-bold transition-all ${
            value === key ? 'bg-white text-ink shadow-sm' : 'text-slate-500 hover:text-slate-700'
          }`}
        >
          <Icon size={13} className={`shrink-0 ${value === key ? 'text-brand' : ''}`} />
          <span className="truncate">{label}</span>
          {counts[key] != null ? <span className="text-[11px] font-semibold text-slate-400">{counts[key]}</span> : null}
        </button>
      ))}
    </div>
  );
}

/** While the claim loads, or when it can't be opened. */
function ClaimLoadState({ claim }) {
  if (claim === undefined) return <p className="text-xs text-slate-400">Loading the claim…</p>;
  return (
    <NoticeBox title="The claim couldn't be loaded">
      Close this row and open it again. The exceptions tab still shows what&apos;s flagged.
    </NoticeBox>
  );
}

/**
 * Exception Requests: the opened row. What's flagged (and why the employee says it's needed),
 * the exception's approval route, and this approver's decision — the same layout as the
 * Pending Approvals panels. A claim's request lists each of its exceptions, decided one by one.
 */
// The claim summary PDF beside the claim's reference, as a small link-style button.
const SUMMARY_LINK =
  'inline-flex items-center gap-1 rounded-md border border-brand/25 bg-white px-1.5 py-0.5 text-[11px] font-bold text-brand hover:bg-brand/5 disabled:opacity-60';

export default function ExceptionApprovalPanel({
  row,
  canDecide,
  hasActed,
  comment,
  onCommentChange,
  rejecting,
  onRejectingChange,
  busy,
  decided,
  onApprove,
  onReject,
  onSubmitItems,
  now,
}) {
  const name = firstName(row.employee);
  const types = row.exception_types?.length ? row.exception_types : [row.exception_type];
  const tr = row.travel_request;
  const isMultiCity = tr?.trip_type === 'MULTI_CITY' && tr?.legs?.length > 0;
  const firstDate = isMultiCity ? tr.legs[0].travel_date : tr?.travel_date;
  const decisions = row.decisions || [];
  const currentIndex = decisions.findIndex((d) => d.status === 'PENDING');
  const nextStep = currentIndex >= 0 ? decisions.slice(currentIndex + 1).find((d) => d.status !== 'APPROVED') : null;
  const waitingOn = currentIndex >= 0 ? formatRole(decisions[currentIndex].required_role) : 'the next approver';
  const items = row.itemized ? row.items || [] : [];
  const waitingItems = items.filter((i) => i.awaiting_current_step);

  // A claim's exception: the whole claim too (every expense, the trip, every bill), so the approver
  // decides with all of it in front of them, not only what's flagged.
  const isClaim = Boolean(row.claim_id) && !tr;
  const [tab, setTab] = useState('exceptions');
  const [claim, setClaim] = useState(undefined);
  const [evidence, setEvidence] = useState(null);
  useEffect(() => {
    if (!isClaim) return undefined;
    let cancelled = false;
    reimbursementApi
      .claimDetail(row.claim_id)
      .then((res) => !cancelled && setClaim(res.data))
      .catch(() => !cancelled && setClaim(null));
    return () => {
      cancelled = true;
    };
  }, [isClaim, row.claim_id]);

  const previewEvidence = async () => {
    try {
      const response = await reimbursementApi.claimRelocationEvidenceBlob(row.claim_id);
      setEvidence({
        blob: response.data,
        type: response.headers['content-type'] || '',
        name: claim?.relocation?.evidence_filename || 'relocation-approval',
        title: `${claim?.relocation?.reference || 'Relocation'} · approval evidence`,
      });
    } catch {
      // Nothing to show; the button stays for another try.
    }
  };

  let decision;
  if (decided) {
    decision = <OutcomeBox ok={decided.ok}>{decided.text}</OutcomeBox>;
  } else if (row.status === 'PENDING' && canDecide && row.itemized) {
    // One decision for the whole claim (15/12/2026): the same Accept / Reject / Send back, with the
    // same note, on every exception this step still has to decide.
    const all = (value, note) =>
      onSubmitItems(waitingItems.map((i) => ({ item_id: i.item_id, decision: value, comment: (note || '').trim() || null })));
    decision = (
      <DecisionBox
        idPrefix={`exception-${row.exception_id}`}
        name={row.employee}
        comment={comment}
        onCommentChange={onCommentChange}
        rejectMode={rejecting}
        onRejectModeChange={onRejectingChange}
        busy={busy}
        onApprove={() => all('ACCEPT', comment)}
        onReject={(reason) => all('REJECT', reason)}
        approveLabel="Approve claim"
        rejectLabel="Reject claim"
        commentPlaceholder="e.g. Only hotel near the plant"
        reasonPlaceholder="e.g. A cheaper option was available"
        extraAction={{
          label: 'Send back',
          icon: Undo2,
          needsComment: true,
          title: `Add a note saying what ${name} needs to change`,
          onClick: () => all('SEND_BACK', comment),
        }}
        hint={
          <>
            Approving accepts {waitingItems.length === 1 ? 'the exception' : `all ${waitingItems.length} exceptions`} and{' '}
            {nextStep ? (
              <>
                passes the claim to <b className="text-ink">{formatRole(nextStep.required_role)}</b>.
              </>
            ) : (
              <>sends the claim to Finance for payment.</>
            )}{' '}
            Send back returns the whole claim to {name} to fix (add a note first); rejecting ends it.
          </>
        }
      />
    );
  } else if (row.status === 'PENDING' && canDecide) {
    decision = (
      <DecisionBox
        idPrefix={`exception-${row.exception_id}`}
        name={row.employee}
        comment={comment}
        onCommentChange={onCommentChange}
        rejectMode={rejecting}
        onRejectModeChange={onRejectingChange}
        busy={busy}
        onApprove={onApprove}
        onReject={onReject}
        approveLabel="Approve exception"
        rejectLabel="Reject exception"
        commentPlaceholder="e.g. Only option available on that date"
        reasonPlaceholder="e.g. A cheaper option was available"
        hint={
          <>
            {nextStep ? (
              <>
                Approving passes it to <b className="text-ink">{formatRole(nextStep.required_role)}</b>.
              </>
            ) : (
              <>Yours is the last approval for this exception.</>
            )}{' '}
            {tr
              ? `Rejecting rejects ${name}'s travel request.`
              : row.claim_id
                ? `Rejecting rejects ${name}'s whole claim.`
                : `Rejecting tells ${name} why.`}
          </>
        }
      />
    );
  } else if (row.status === 'PENDING') {
    decision = hasActed ? (
      <NoticeBox tone="emerald" title="You've decided your step">
        It&apos;s now waiting on {waitingOn}.
      </NoticeBox>
    ) : (
      <NoticeBox title={`Waiting on ${waitingOn}`}>This step isn&apos;t yours to decide.</NoticeBox>
    );
  } else if (row.status === 'SENT_BACK') {
    decision = (
      <NoticeBox tone="orange" title={`Sent back to ${name}`}>
        {row.items?.some((i) => i.status === 'SENT_BACK')
          ? `Waiting for ${name} to change ${row.items.filter((i) => i.status === 'SENT_BACK').map(itemName).join(', ')} and resubmit. It then comes back to the step that sent it back.`
          : `Waiting for ${name} to resubmit.`}
      </NoticeBox>
    );
  } else if (row.status === 'APPROVED') {
    decision = <OutcomeBox ok>Approved{row.decided_by ? ` by ${row.decided_by}` : ''}.</OutcomeBox>;
  } else if (row.status === 'REJECTED') {
    decision = (
      <OutcomeBox ok={false}>
        Rejected{row.decided_by ? ` by ${row.decided_by}` : ''}.{row.decision_comment ? ` “${row.decision_comment}”` : ''}
      </OutcomeBox>
    );
  } else {
    decision = (
      <NoticeBox title="Cancelled">{row.decision_comment || 'This exception request was cancelled.'}</NoticeBox>
    );
  }

  return (
    <ApprovalDetailGrid
      columns={`grid-cols-1 ${isClaim ? 'lg:grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)_minmax(0,1.1fr)]' : 'lg:grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)_minmax(0,1.1fr)]'}`}
    >
      <DetailColumn first title={isClaim ? 'The claim' : "What's flagged"} label="Exception details">
        {isClaim ? (
          <ClaimTabs
            value={tab}
            onChange={setTab}
            counts={{
              exceptions: row.itemized ? items.length : 1,
              invoices: claim ? (claim.linked_invoices || []).length + (claim.vehicle_trips || []).length : null,
            }}
          />
        ) : null}

        {isClaim && tab === 'claim' ? (
          claim ? (
            <>
              <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
                <ReimbursementCategoryBadge category={claim.reimbursement_category} />
                {claim.submitted_at ? <span>Submitted {formatDate(claim.submitted_at)}</span> : null}
                <ClaimSummaryButton claimId={row.claim_id} reference={row.claim_ref} label="Summary PDF" className={SUMMARY_LINK} />
              </div>
              <ClaimSummaryDetails claim={claim} showTrip hideExceptions onPreviewEvidence={previewEvidence} />
            </>
          ) : (
            <ClaimLoadState claim={claim} />
          )
        ) : null}

        {isClaim && tab === 'invoices' ? (
          claim ? (
            <>
              <ClaimInvoiceList invoices={claim.linked_invoices || []} employeeName={claim.employee_name} />
              {claim.vehicle_trips?.length ? (
                <div className="rounded-xl border border-slate-200 bg-white px-3.5 py-3">
                  <VehicleTripsList trips={claim.vehicle_trips} />
                </div>
              ) : null}
            </>
          ) : (
            <ClaimLoadState claim={claim} />
          )
        ) : null}

        {isClaim && tab !== 'exceptions' ? null : row.itemized ? (
          <>
            <FactGrid
              facts={[
                {
                  label: 'Claim',
                  value: (
                    <span className="inline-flex flex-wrap items-center gap-2">
                      <Link to={`/claims/${row.claim_id}`} className="text-brand hover:underline">
                        {row.claim_ref} ↗
                      </Link>
                      <ClaimSummaryButton claimId={row.claim_id} reference={row.claim_ref} label="Summary PDF" className={SUMMARY_LINK} />
                    </span>
                  ),
                },
                { label: 'Exceptions', value: items.length },
                { label: 'Total', value: row.claimed_amount != null ? money(row.claimed_amount) : null },
              ]}
            />
            <div className="space-y-2">
              {items.map((item) => (
                <ExceptionItemCard key={item.item_id} item={item} name={name} />
              ))}
            </div>
          </>
        ) : (
          <div className="space-y-2 rounded-[10px] border border-amber-200/80 bg-amber-50/60 px-3.5 py-3">
            {types.map((type) => (
              <div key={type} className="text-[12.5px] leading-relaxed">
                <div className="flex items-center gap-1.5 font-bold text-amber-900">
                  <AlertTriangle size={13} className="shrink-0" /> {formatExceptionType(type)}
                </div>
                <div className="text-slate-600">{describeExceptionType(type)}</div>
              </div>
            ))}
          </div>
        )}

        {row.travel_change ? (
          <div>
            <p className="mb-1.5 text-[10.5px] font-bold uppercase tracking-[0.07em] text-slate-400">
              The change asked for · {row.travel_change.reference}
            </p>
            <ChangeDiffList diff={row.travel_change.diff} viewer="approver" />
            <p className="mb-0 mt-2 text-[10.5px] font-bold uppercase tracking-[0.07em] text-slate-400">The trip as it is now</p>
          </div>
        ) : null}
        {tr ? (
          <>
            {isMultiCity ? (
              <div className="space-y-1.5">
                {tr.legs.map((leg, i) => {
                  const LegIcon = MODE_ICONS[leg.travel_mode || tr.travel_mode] || Plane;
                  return (
                    <div key={i} className="flex items-center gap-2.5 rounded-[10px] bg-slate-50 px-3 py-2">
                      <LegIcon size={15} className="shrink-0 text-brand" />
                      <span className="min-w-0 flex-1 text-[13px] font-bold text-ink">
                        {leg.from_city} <span className="font-medium text-slate-400">→</span> {leg.to_city}
                      </span>
                      <span className="shrink-0 text-[11.5px] text-slate-500">{leg.travel_date ? formatDate(leg.travel_date) : ''}</span>
                    </div>
                  );
                })}
              </div>
            ) : (
              <Journey from={tr.from_city} to={tr.to_city} icon={MODE_ICONS[tr.travel_mode] || Plane} />
            )}
            <FactGrid
              facts={[
                { label: 'Travel date', value: firstDate ? formatDate(firstDate) : null, hint: daysFromToday(firstDate) },
                { label: 'Return date', value: tr.return_date ? formatDate(tr.return_date) : null },
                { label: 'Mode', value: !isMultiCity && tr.travel_mode ? titleCase(tr.travel_mode) : null },
                { label: 'Trip type', value: tr.trip_type ? titleCase(tr.trip_type) : null },
                { label: 'Purpose', value: tr.purpose },
                { label: 'Project code', value: tr.project_code },
              ]}
            />
          </>
        ) : row.itemized || (isClaim && tab !== 'exceptions') ? null : (
          <FactGrid
            facts={[
              {
                label: 'Claim',
                value: row.claim_id ? (
                  <span className="inline-flex flex-wrap items-center gap-2">
                    <Link to={`/claims/${row.claim_id}`} className="text-brand hover:underline">
                      {row.claim_ref} ↗
                    </Link>
                    <ClaimSummaryButton claimId={row.claim_id} reference={row.claim_ref} label="Summary PDF" className={SUMMARY_LINK} />
                  </span>
                ) : (
                  row.claim_ref
                ),
              },
              { label: 'Flagged expense', value: row.expense_category_name },
              { label: 'Amount', value: row.claimed_amount != null ? money(row.claimed_amount) : null },
            ]}
          />
        )}

        {tr ? <EditedByAdminNote edits={tr.admin_edits} /> : null}
        {tr ? <TravellerId request={tr} /> : null}
        {tr && !row.travel_change ? <TravelPicksSummary request={tr} name={name} /> : null}
        {row.itemized || (isClaim && tab !== 'exceptions') ? null : (
          <Quote title={`Reason from ${name}`} text={row.description} empty="No reason given" />
        )}
        {tr?.notes ? <Quote title="Trip notes" text={tr.notes} /> : null}
      </DetailColumn>

      <DetailColumn title="Approval route" className="max-lg:border-l-0 max-lg:border-t">
        <RouteTimeline items={exceptionRouteItems(row, { canDecide, decided, now })} />
      </DetailColumn>

      <DetailColumn title="Your decision" className="max-lg:border-l-0 max-lg:border-t">
        {decision}
      </DetailColumn>
      <TicketPreviewDrawer
        open={Boolean(evidence)}
        onClose={() => setEvidence(null)}
        blob={evidence?.blob}
        contentType={evidence?.type}
        filename={evidence?.name}
        title={evidence?.title}
      />
    </ApprovalDetailGrid>
  );
}
