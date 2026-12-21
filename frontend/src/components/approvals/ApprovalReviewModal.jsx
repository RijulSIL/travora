import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { AlertTriangle, ChevronDown, CreditCard, Undo2, X } from 'lucide-react';

import { firstName, NoticeBox, OutcomeBox, Quote } from './ApprovalDetail';
import { ExceptionItemCard, exceptionRouteItems } from './ExceptionApprovalPanel';
import { EmployeeCard, FactLine, MoneyTable, RouteSteps, StorySection, rupees } from './StoryReview';
import { ClaimBankAccount } from '../claims/BankDetails';
import ClaimExceptionList from '../claims/ClaimExceptionList';
import ClaimInvoiceList from '../claims/ClaimInvoiceList';
import { RelocationClaimPanel } from '../claims/ClaimRelocationSteps';
import ClaimSummaryButton from '../claims/ClaimSummaryButton';
import { ClaimNotes } from '../claims/ClaimSummaryDetails';
import { claimRouteItems } from '../claims/claimRoute';
import { RelocationMoveDetails, relocationRouteItems } from '../claims/RelocationApprovalPanel';
import VehicleTripsList from '../claims/VehicleTripsList';
import { TravelChangeDetails, changeRouteItems } from '../travel/TravelChangeApprovalPanel';
import { ChangeDiffList } from '../travel/TripChangeHistory';
import { TravelTripDetails, travelRouteItems } from '../travel/TravelApprovalPanel';
import { isMixed } from '../travel/legBooking';
import TicketPreviewDrawer from '../ui/TicketPreviewDrawer';
import useBodyScrollLock from '../../hooks/useBodyScrollLock';
import useToast from '../../hooks/useToast';
import { reimbursementApi } from '../../services/reimbursementApi';
import { useAuthStore } from '../../store/authStore';
import { normalizeApiError } from '../../utils/apiErrors';
import { describeExceptionType, formatDate, formatExceptionType, formatRole } from '../../utils/formatters';

/*
 * The review window for everything in the approvals inbox (one window for every kind, chosen
 * 15/12/2026): who is asking (with their impact level), what it's for, where the money went against
 * their limits, what's outside policy and the employee's reasons, who decides — and the decision,
 * kept in view at the bottom.
 *
 * `item` is one inbox row (pages/PendingApprovals.jsx: inboxItems): kind claim | travel | change |
 * relocation | exception, with the queue row it came from, and `exception` when an exception route
 * decides it (a claim with exceptions, a trip or a change asking to go past policy). `onDecided(key,
 * outcome)` tells the inbox; the window stays open with the outcome.
 *
 * The Payment Queue opens it too (since 15/12/2026), with `item.onPay`: a claim ready for payment then
 * ends in a "Record payment" bar instead of a decision.
 */

const BTN = 'inline-flex h-10 items-center gap-1.5 rounded-[10px] border px-4 text-[13px] font-bold transition-colors disabled:cursor-not-allowed disabled:opacity-50';

const KIND_LABEL = {
  claim: 'Claim',
  travel: 'Travel request',
  change: 'Trip change',
  relocation: 'Relocation',
  exception: 'Policy exception',
};

/** Approve with an optional note; Reject (and Send back, when given) need the note. */
function SimpleDecision({ name, busy, decided, approveLabel = 'Approve', rejectLabel = 'Reject', onApprove, onReject, onSendBack, hint }) {
  const [note, setNote] = useState('');
  const [error, setError] = useState(null);
  if (decided) return <OutcomeBox ok={decided.ok}>{decided.text}</OutcomeBox>;
  const who = firstName(name);
  const needNote = (what, run) => {
    if (!note.trim()) {
      setError(`Add a note so ${who} knows ${what}.`);
      return;
    }
    setError(null);
    run(note.trim());
  };
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-start gap-2.5">
        <label className="min-w-[240px] flex-1">
          <span className="sr-only">Note to {who}</span>
          <textarea
            rows={1}
            maxLength={2000}
            value={note}
            onChange={(e) => {
              setNote(e.target.value);
              if (error && e.target.value.trim()) setError(null);
            }}
            placeholder={`Note to ${who}: optional to approve, needed to reject${onSendBack ? ' or send back' : ''}`}
            className="min-h-10 w-full resize-y rounded-[10px] border border-slate-200 bg-white px-3 py-2 text-[13px] text-ink outline-none focus:border-brand focus:ring-[3px] focus:ring-brand/10"
          />
        </label>
        <div className="flex flex-wrap gap-2">
          <button type="button" disabled={busy} onClick={() => needNote('why it was rejected', onReject)} className={`${BTN} border-rose-200 bg-white text-rose-700 hover:bg-rose-50`}>
            <X size={14} /> {rejectLabel}
          </button>
          {onSendBack ? (
            <button type="button" disabled={busy} onClick={() => needNote('what to change', onSendBack)} className={`${BTN} border-slate-200 bg-white text-slate-700 hover:bg-slate-50`}>
              <Undo2 size={14} /> Send back
            </button>
          ) : null}
          <button type="button" disabled={busy} onClick={() => onApprove(note.trim() || null)} className={`${BTN} border-brand bg-brand px-5 text-white hover:bg-brand/90`}>
            {busy ? 'Working…' : approveLabel}
          </button>
        </div>
      </div>
      {error ? <p className="m-0 text-[12px] font-semibold text-rose-700">{error}</p> : null}
      {hint ? <p className="m-0 text-[11.5px] leading-relaxed text-slate-500">{hint}</p> : null}
    </div>
  );
}

/** The Payment Queue's bottom bar: every approval is done, so the one thing left is to pay. */
function PayBar({ amount, claimed, onPay }) {
  const differs = claimed != null && Number(claimed) !== Number(amount);
  return (
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div className="min-w-0">
        <div className="text-[11.5px] font-bold uppercase tracking-wide text-slate-500">Approved to pay</div>
        <div className="font-mono text-xl font-extrabold tabular-nums text-ink">
          {rupees(amount)}
          {differs ? <span className="ml-2 font-sans text-[12px] font-semibold text-slate-500">of {rupees(claimed)} claimed</span> : null}
        </div>
        <p className="m-0 text-[11.5px] text-slate-500">Every approval is done. TDS and any advance are taken off in the next step, with the bank reference (UTR).</p>
      </div>
      <button type="button" onClick={onPay} className={`${BTN} border-brand bg-brand px-5 text-white hover:bg-brand/90`}>
        <CreditCard size={15} /> Record payment
      </button>
    </div>
  );
}

/** What's outside policy on a trip or change (not a claim): each type and the employee's reason. */
function TravelExceptionSection({ n, exc, name }) {
  const types = exc.exception_types?.length ? exc.exception_types : [exc.exception_type];
  return (
    <StorySection n={n} title="Why it's outside policy" tone="amber">
      {types.map((type) => (
        <div key={type} className="text-[13px] leading-relaxed">
          <div className="font-bold text-amber-900">{formatExceptionType(type)}</div>
          <div className="text-slate-600">{describeExceptionType(type)}</div>
        </div>
      ))}
      <Quote title={`${firstName(name)}'s reason`} text={exc.description} empty="No reason given" />
    </StorySection>
  );
}

/** Steps for the exception route, once it's decided here (the row itself isn't reloaded). */
function excRoute(exc, decided, now) {
  return exceptionRouteItems(exc, { canDecide: true, decided, now });
}

function decideExceptionMessages(exc, approve, comment) {
  const steps = exc.decisions || [];
  const current = steps.findIndex((d) => d.status === 'PENDING');
  const next = steps.find((d, i) => i > current && d.status === 'AWAITING');
  if (!approve) return { ok: false, pill: 'Rejected', text: `Rejected. ${exc.employee || 'The employee'} has been told why.` };
  return {
    ok: true,
    pill: next ? `Approved → ${formatRole(next.required_role)}` : 'Approved',
    text: `Approved${comment ? ' with your comment' : ''}. ${
      next
        ? `It moves on to ${formatRole(next.required_role)}.`
        : exc.travel_change
          ? `${exc.travel_change.reference} is made: the trip is changed and its bookers are told.`
          : exc.travel_request
            ? 'The travel request moves on to its approvers.'
            : 'That was the last approval.'
    }`,
  };
}

// ---------------------------------------------------------------- claims

function claimMoneyRows(claim) {
  const rows = (claim.expenses || []).map((e) => {
    const bills = (e.invoice_breakdown || []).map((b) => b.vendor_name).filter(Boolean);
    const flagged = e.policy_status && e.policy_status !== 'OK';
    return {
      key: `e-${e.id}`,
      label: e.category_name,
      sub: bills.length ? `${[...new Set(bills)].slice(0, 2).join(', ')}${bills.length > 2 ? ` +${bills.length - 2} more` : ''}` : null,
      claimed: e.amount,
      limit: e.cap_amount,
      flagged,
      note: flagged ? (e.exception_type ? formatExceptionType(e.exception_type) : 'Outside policy') : null,
    };
  });
  const rides = claim.vehicle_trips || [];
  if (rides.length) {
    rows.push({
      key: 'rides',
      label: 'Travel without a bill',
      sub: `${rides.length} ride${rides.length === 1 ? '' : 's'}: own vehicle per km, or cash`,
      claimed: rides.reduce((sum, r) => sum + Number(r.amount || 0), 0),
      limit: null,
      flagged: false,
      note: 'No bill',
    });
  }
  return rows;
}

function ClaimStory({ item, decided, setDecided, onDecided, now, preview }) {
  const exc = item.exception?.itemized || item.exception?.claim_id ? item.exception : null;
  const claimId = item.claimId;
  const { showToast } = useToast();
  const viewerName = useAuthStore((s) => s.profile?.full_name);
  const [claim, setClaim] = useState(undefined);
  const [chain, setChain] = useState(null);
  const [busy, setBusy] = useState(false);
  const [billsOpen, setBillsOpen] = useState(false);
  const [reload, setReload] = useState(0);

  useEffect(() => {
    let cancelled = false;
    reimbursementApi
      .claimDetail(claimId)
      .then((res) => !cancelled && setClaim(res.data))
      .catch(() => !cancelled && setClaim(null));
    reimbursementApi
      .approvalChain(claimId)
      .then((res) => !cancelled && setChain(res.data || null))
      .catch(() => !cancelled && setChain(null));
    return () => {
      cancelled = true;
    };
  }, [claimId, reload]);

  const name = claim?.employee_name || item.name;
  const who = firstName(name);
  const stages = chain?.stages || [];
  const pending = stages.find((s) => s.status === 'PENDING');
  const nextStage = stages.find((s) => pending && s.stage_number > pending.stage_number && s.status === 'NOT_STARTED');
  const passedOver = stages.filter((s) => s.status === 'SLA_SKIPPED' && s.stage_number < (chain?.current_approval_stage ?? 0)).map((s) => s.label);
  const items = exc?.itemized ? exc.items || [] : [];
  const waiting = items.filter((i) => i.awaiting_current_step);
  const excSteps = exc?.decisions || [];
  const excCurrent = excSteps.findIndex((d) => d.status === 'PENDING');
  const excNext = excCurrent >= 0 ? excSteps.slice(excCurrent + 1).find((d) => d.status !== 'APPROVED') : null;

  const finish = (outcome) => {
    setDecided(outcome);
    onDecided(item.key, outcome);
    setReload((k) => k + 1);
  };
  const act = async (run, outcome, toast) => {
    setBusy(true);
    try {
      await run();
      showToast(toast, 'success');
      finish(outcome);
    } catch (e) {
      showToast(normalizeApiError(e).message, 'error');
    } finally {
      setBusy(false);
    }
  };

  const approve = (comment) =>
    act(
      () => reimbursementApi.approveClaim(claimId, { comment: comment || undefined }),
      {
        ok: true,
        pill: nextStage ? `Approved → ${nextStage.label}` : 'Approved → payment',
        text: `Approved${comment ? ' with your note' : ''}. ${nextStage ? `It has moved on to ${nextStage.label}.` : 'It has moved on for payment.'}`,
      },
      'Claim approved',
    );
  const sendBack = (comment) =>
    act(() => reimbursementApi.sendBackClaim(claimId, { comment }), { ok: false, pill: 'Sent back', text: `Sent back to ${who} with your note, to fix and resubmit.` }, 'Claim sent back');
  const reject = (reason) =>
    act(() => reimbursementApi.rejectClaim(claimId, { reason }), { ok: false, pill: 'Rejected', text: `Rejected. ${who} has been told why.` }, 'Claim rejected');
  // One decision for the whole claim (15/12/2026): the same Accept / Reject / Send back, with the
  // same note, on every exception this step still has to decide.
  const decideAll = (decision, note) => {
    const outcome =
      decision === 'REJECT'
        ? { ok: false, pill: 'Rejected', text: `Rejected. ${who}'s claim is rejected and they've been told why.` }
        : decision === 'SEND_BACK'
          ? { ok: false, pill: 'Sent back', text: `Sent back to ${who} with your note. It comes back to you once they resubmit.` }
          : excNext
            ? { ok: true, pill: `Approved → ${formatRole(excNext.required_role)}`, text: `Approved. The exceptions are accepted and the claim moves on to ${formatRole(excNext.required_role)}.` }
            : { ok: true, pill: 'Approved → payment', text: 'Approved. The exceptions are accepted, so the claim goes to Finance for payment.' };
    const decisions = waiting.map((i) => ({ item_id: i.item_id, decision, comment: note || null }));
    const toast = { ACCEPT: 'Claim approved', REJECT: 'Claim rejected', SEND_BACK: 'Claim sent back' }[decision];
    return act(() => reimbursementApi.decideExceptionItems(exc.exception_id, { decisions }), outcome, toast);
  };

  const category = claim?.reimbursement_category || item.claimCategory || 'TRAVEL';
  const gst = claim?.compliance_report?.gst_summary || {};
  const tax = Number(gst.cgst || 0) + Number(gst.sgst || 0) + Number(gst.igst || 0) + Number(gst.other_tax || 0);
  const advance = Number(claim?.advance_received || 0);
  const otherExceptions = !exc ? chain?.exceptions || [] : [];
  let n = 0;

  const sections = [];
  if (claim === null) {
    sections.push(
      <NoticeBox key="err" title="The claim couldn't be loaded">
        Close this window and open it again.{exc ? ' The exceptions below can still be decided.' : ''}
      </NoticeBox>,
    );
  }
  if (claim) {
    if (category === 'TRAVEL') {
      const trips = claim.linked_trips || [];
      sections.push(
        <StorySection key="trip" n={++n} title="The trip">
          <p className="m-0 text-[15px] leading-relaxed text-ink">
            Travelled <b>{claim.from_city || '—'} → {claim.destination_city || '—'}</b>
            {claim.departure_date ? (
              <>
                {' '}
                from <b>{formatDate(claim.departure_date)}</b>
                {claim.return_date ? (
                  <>
                    {' '}
                    to <b>{formatDate(claim.return_date)}</b>
                  </>
                ) : null}
              </>
            ) : null}
            {claim.trip_purpose ? (
              <>
                {' '}
                for <b>{claim.trip_purpose}</b>
              </>
            ) : null}
            .
          </p>
          <FactLine
            facts={[
              { label: 'Travel type', value: claim.travel_type === 'PROJECT' ? 'Project' : 'Non-project' },
              { label: 'Project code', value: claim.project_code },
              { label: 'City group', value: claim.destination_city_group },
              { label: 'Submitted', value: claim.submitted_at ? formatDate(claim.submitted_at) : null },
            ]}
          />
          {trips.length ? (
            <ul className="m-0 flex list-none flex-wrap gap-2 p-0">
              {trips.map((t) => (
                <li key={t.id} className="inline-flex items-center gap-2 rounded-[10px] bg-slate-50 px-3 py-1.5 text-[12.5px] text-slate-700">
                  <b className="text-ink">
                    {t.from_city} → {t.to_city}
                  </b>
                  <span>{formatDate(t.travel_date)}</span>
                  {t.status === 'CANCELLED' ? <span className="font-bold text-rose-700">Cancelled</span> : null}
                  {t.desk_ticket_id ? (
                    <button type="button" className="text-xs font-bold text-brand hover:underline" onClick={() => preview.ticket(t)}>
                      Ticket
                    </button>
                  ) : null}
                </li>
              ))}
            </ul>
          ) : null}
        </StorySection>,
      );
    } else if (category === 'RELOCATION' && claim.relocation) {
      sections.push(
        <StorySection key="move" n={++n} title="The move">
          <RelocationClaimPanel relocation={claim.relocation} onPreviewEvidence={() => preview.evidence(claim)} />
        </StorySection>,
      );
    } else {
      sections.push(
        <StorySection key="what" n={++n} title="What it's for">
          {claim.description || claim.remarks ? <ClaimNotes claim={claim} /> : <p className="m-0 text-[13px] text-slate-500">No description given.</p>}
        </StorySection>,
      );
    }

    const bills = claim.linked_invoices || [];
    sections.push(
      <StorySection
        key="money"
        n={++n}
        title="Where the money went"
        aside={<ClaimSummaryButton claimId={claim.id} reference={claim.claim_reference} label="Summary PDF" className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-xs font-bold text-brand hover:bg-slate-50 disabled:opacity-60" />}
      >
        <MoneyTable rows={claimMoneyRows(claim)} levelCode={item.card?.impact_level_code || item.level} />
        <p className="m-0 text-[12px] text-slate-500">
          {tax ? `Includes ${rupees(tax)} tax. ` : ''}
          {advance ? `Advance taken: ${rupees(advance)}. ` : ''}
          {claim.compliance_report?.net_payable != null ? (
            <>
              Payable: <b className="text-ink">{rupees(claim.compliance_report.net_payable)}</b>.
            </>
          ) : null}
        </p>
        {claim.status !== 'DRAFT' ? <ClaimBankAccount claimId={claim.id} compact /> : null}
        {bills.length || claim.vehicle_trips?.length ? (
          <div className="rounded-xl border border-slate-200">
            <button
              type="button"
              aria-expanded={billsOpen}
              onClick={() => setBillsOpen((v) => !v)}
              className="flex w-full items-center justify-between px-3.5 py-2.5 text-left text-[12.5px] font-bold text-ink"
            >
              Bills ({bills.length}){claim.vehicle_trips?.length ? ` and ${claim.vehicle_trips.length} ride${claim.vehicle_trips.length === 1 ? '' : 's'} without a bill` : ''}
              <ChevronDown size={14} className={`transition-transform ${billsOpen ? 'rotate-180' : ''}`} />
            </button>
            {billsOpen ? (
              <div className="space-y-2.5 border-t border-slate-200 p-3">
                <ClaimInvoiceList invoices={bills} employeeName={claim.employee_name} />
                {claim.vehicle_trips?.length ? <VehicleTripsList trips={claim.vehicle_trips} /> : null}
              </div>
            ) : null}
          </div>
        ) : null}
      </StorySection>,
    );
  }

  if (exc) {
    sections.push(
      <StorySection key="exc" n={++n} title={`Why it's over: ${items.length || 1} exception${items.length === 1 ? '' : 's'}`} tone="amber">
        {items.length ? (
          items.map((it) => (
            <ExceptionItemCard key={it.item_id} item={it} name={who} />
          ))
        ) : (
          <TravelExceptionBody exc={exc} name={name} />
        )}
      </StorySection>,
    );
  } else if (otherExceptions.length) {
    sections.push(
      <StorySection key="exc" n={++n} title={`Policy exceptions: ${otherExceptions.length}`} tone="amber">
        <ClaimExceptionList exceptions={otherExceptions} />
      </StorySection>,
    );
  }

  const route = exc ? excRoute(exc, decided, now) : claim && chain ? claimRouteItems(claim, chain, { viewerName, decided, now }) : null;
  sections.push(
    <StorySection key="route" n={++n} title="Who decides">
      {passedOver.length && !decided ? (
        <NoticeBox tone="orange" title="SLA missed earlier">
          {passedOver.join(', ')} didn&apos;t act within the SLA, so this claim was passed on.
        </NoticeBox>
      ) : null}
      {route ? <RouteSteps items={route} /> : <p className="m-0 text-xs text-slate-400">Loading the route…</p>}
    </StorySection>,
  );

  let footer;
  if (decided) footer = <OutcomeBox ok={decided.ok}>{decided.text}</OutcomeBox>;
  else if (item.onPay && claim?.status === 'READY_FOR_PAYMENT')
    footer = <PayBar amount={claim.compliance_report?.net_payable ?? item.amount} claimed={claim.compliance_report?.total_claimed} onPay={item.onPay} />;
  else if (exc?.itemized && exc.status === 'PENDING')
    footer = (
      <SimpleDecision
        name={name}
        busy={busy}
        approveLabel="Approve claim"
        onApprove={(note) => decideAll('ACCEPT', note)}
        onReject={(note) => decideAll('REJECT', note)}
        onSendBack={(note) => decideAll('SEND_BACK', note)}
        hint={`Approving accepts ${waiting.length === 1 ? 'the exception' : `all ${waiting.length} exceptions`} and ${
          excNext ? `passes the claim to ${formatRole(excNext.required_role)}` : 'sends the claim to Finance for payment'
        }. Send back returns the whole claim to ${who} to fix; rejecting ends it.`}
      />
    );
  else if (exc && exc.status === 'PENDING')
    footer = (
      <SimpleDecision
        name={name}
        busy={busy}
        approveLabel="Approve exception"
        onApprove={(c) => act(() => reimbursementApi.decideException(exc.exception_id, { approve: true, comment: c }), decideExceptionMessages(exc, true, c), 'Exception approved')}
        onReject={(r) => act(() => reimbursementApi.decideException(exc.exception_id, { approve: false, comment: r }), decideExceptionMessages(exc, false, r), 'Exception rejected')}
        hint={`Rejecting rejects ${who}'s whole claim.`}
      />
    );
  else if (claim?.status === 'IN_APPROVAL')
    footer = (
      <SimpleDecision
        name={name}
        busy={busy}
        approveLabel="Approve claim"
        onApprove={approve}
        onReject={reject}
        onSendBack={sendBack}
        hint={`${nextStage ? `Approving passes it to ${nextStage.label}.` : 'Approving sends it on for payment.'} Send back returns it to ${who} to fix; rejecting ends it.`}
      />
    );
  else if (claim) footer = <NoticeBox>This claim isn&apos;t waiting on a decision from you right now.</NoticeBox>;
  else footer = <p className="m-0 text-xs text-slate-400">Loading…</p>;

  return <StoryLayout item={item} sections={sections} footer={footer} />;
}

function TravelExceptionBody({ exc, name }) {
  const types = exc.exception_types?.length ? exc.exception_types : [exc.exception_type];
  return (
    <>
      {types.map((type) => (
        <div key={type} className="text-[13px] leading-relaxed">
          <div className="font-bold text-amber-900">{formatExceptionType(type)}</div>
          <div className="text-slate-600">{describeExceptionType(type)}</div>
        </div>
      ))}
      <Quote title={`${firstName(name)}'s reason`} text={exc.description} empty="No reason given" />
    </>
  );
}

// ---------------------------------------------------------------- travel requests and changes

function useDecider(item, setDecided, onDecided) {
  const { showToast } = useToast();
  const [busy, setBusy] = useState(false);
  const act = async (run, outcome, toast) => {
    setBusy(true);
    try {
      const res = await run();
      const result = typeof outcome === 'function' ? outcome(res?.data) : outcome;
      showToast(toast, 'success');
      setDecided(result);
      onDecided(item.key, result);
    } catch (e) {
      showToast(normalizeApiError(e).message, 'error');
    } finally {
      setBusy(false);
    }
  };
  return { busy, act };
}

function exceptionDecision(exc, name, busy, act, hint) {
  return (
    <SimpleDecision
      name={name}
      busy={busy}
      approveLabel="Approve exception"
      onApprove={(c) => act(() => reimbursementApi.decideException(exc.exception_id, { approve: true, comment: c }), decideExceptionMessages(exc, true, c), 'Exception approved')}
      onReject={(r) => act(() => reimbursementApi.decideException(exc.exception_id, { approve: false, comment: r }), decideExceptionMessages(exc, false, r), 'Exception rejected')}
      hint={hint}
    />
  );
}

function TravelStory({ item, decided, setDecided, onDecided, now }) {
  const exc = item.exception;
  const request = item.travel?.request || exc?.travel_request;
  const name = item.name;
  const who = firstName(name);
  const [chain, setChain] = useState(null);
  const { busy, act } = useDecider(item, setDecided, onDecided);

  useEffect(() => {
    if (exc || !request) return undefined;
    let cancelled = false;
    reimbursementApi
      .travelRequestApprovalChain(request.id)
      .then((res) => !cancelled && setChain(res.data))
      .catch(() => !cancelled && setChain({ stages: [], exception_stages: [] }));
    return () => {
      cancelled = true;
    };
  }, [exc, request, decided]);

  const stages = chain?.stages || [];
  const current = stages.find((s) => s.status === 'PENDING');
  const next = stages.find((s) => current && s.stage_number > current.stage_number && s.status === 'NOT_STARTED');
  let n = 0;
  const sections = [
    <StorySection key="trip" n={++n} title="The trip">
      <TravelTripDetails request={request} employeeName={name} />
    </StorySection>,
  ];
  if (exc) sections.push(<TravelExceptionSection key="exc" n={++n} exc={exc} name={name} />);
  else if (request.exception) {
    sections.push(
      <StorySection key="exc" n={++n} title="Policy exception on this trip" tone="amber">
        <p className="m-0 text-[13px] text-amber-900">
          {formatExceptionType(request.exception.exception_type)}
          {request.exception.status ? ` · ${String(request.exception.status).toLowerCase().replace('_', ' ')}` : ''}
        </p>
      </StorySection>,
    );
  }
  const route = exc ? excRoute(exc, decided, now) : chain ? travelRouteItems(request, chain, { employeeName: name, decided, now }) : null;
  sections.push(
    <StorySection key="route" n={++n} title="Who decides">
      {route ? <RouteSteps items={route} /> : <p className="m-0 text-xs text-slate-400">Loading the route…</p>}
    </StorySection>,
  );

  const footer = decided ? (
    <OutcomeBox ok={decided.ok}>{decided.text}</OutcomeBox>
  ) : exc ? (
    exceptionDecision(exc, name, busy, act, `Rejecting rejects ${who}'s travel request.`)
  ) : (
    <SimpleDecision
      name={name}
      busy={busy}
      approveLabel="Approve trip"
      onApprove={(comment) =>
        act(
          () => reimbursementApi.travelApprove(request.id, { comment }),
          (updated) => {
            const toDesk = updated?.status === 'APPROVED';
            return {
              ok: true,
              pill: toDesk ? 'Approved → booking' : 'Approved → next stage',
              text: `Approved${comment ? ' with your note' : ''}. ${toDesk ? 'It has gone for booking.' : 'It has moved on to the next approver.'}`,
            };
          },
          'Request approved',
        )
      }
      onReject={(reason) =>
        act(() => reimbursementApi.travelReject(request.id, { reason }), { ok: false, pill: 'Rejected', text: `Rejected. ${who} has been told why.` }, 'Request rejected')
      }
      hint={
        <>
          {!chain
            ? null
            : next
              ? `Approving passes it to ${next.label}. `
              : request.booked_by === 'SELF'
                ? `Yours is the last approval: approving asks ${who} to upload their tickets. `
                : isMixed(request)
                  ? `Yours is the last approval: the company's legs go for booking and ${who} uploads theirs. `
                  : 'Yours is the last approval: approving sends it for booking. '}
          Rejecting ends the request and tells {who} why.
        </>
      }
    />
  );
  return <StoryLayout item={item} sections={sections} footer={footer} />;
}

function ChangeStory({ item, decided, setDecided, onDecided, now }) {
  const exc = item.exception;
  const change = item.change;
  const name = item.name;
  const who = firstName(name);
  const { busy, act } = useDecider(item, setDecided, onDecided);
  let n = 0;
  const sections = [];
  if (change) {
    sections.push(
      <StorySection key="change" n={++n} title="The change asked for">
        <TravelChangeDetails change={change} />
      </StorySection>,
    );
  } else {
    sections.push(
      <StorySection key="change" n={++n} title={`The change asked for · ${exc.travel_change.reference}`}>
        <ChangeDiffList diff={exc.travel_change.diff} viewer="approver" />
      </StorySection>,
    );
    if (exc.travel_request) {
      sections.push(
        <StorySection key="trip" n={++n} title="The trip as it is now">
          <TravelTripDetails request={exc.travel_request} employeeName={name} />
        </StorySection>,
      );
    }
  }
  if (exc) sections.push(<TravelExceptionSection key="exc" n={++n} exc={exc} name={name} />);
  const route = exc ? excRoute(exc, decided, now) : changeRouteItems(change, { decided, now });
  sections.push(
    <StorySection key="route" n={++n} title="Who decides">
      <RouteSteps items={route} />
    </StorySection>,
  );
  const stages = change?.stages || [];
  const current = stages.find((s) => s.status === 'PENDING');
  const next = stages.find((s) => current && s.stage_number > current.stage_number && s.status === 'NOT_STARTED');
  const footer = decided ? (
    <OutcomeBox ok={decided.ok}>{decided.text}</OutcomeBox>
  ) : exc ? (
    exceptionDecision(exc, name, busy, act, `Rejecting rejects the change; the trip stays as it is.`)
  ) : (
    <SimpleDecision
      name={name}
      busy={busy}
      approveLabel="Approve change"
      onApprove={(comment) =>
        act(
          () => reimbursementApi.travelApproveChange(change.id, { comment }),
          (updated) => {
            const done = updated?.status === 'APPROVED';
            return {
              ok: true,
              pill: done ? 'Approved → trip changed' : 'Approved → next stage',
              text: `Approved${comment ? ' with your note' : ''}. ${
                done ? `${change.trip_reference} has been changed, and whoever books each leg is told what to do.` : 'It has moved on to the next approver.'
              }`,
            };
          },
          'Change approved',
        )
      }
      onReject={(reason) =>
        act(
          () => reimbursementApi.travelRejectChange(change.id, { reason }),
          { ok: false, pill: 'Rejected', text: `Rejected. ${who} has been told why; the trip stays as it was.` },
          'Change rejected',
        )
      }
      hint={`${next ? `Approving passes it to ${next.label}.` : 'Yours is the last approval: approving changes the trip and tells whoever books each leg what to do.'} Rejecting leaves the trip as it is.`}
    />
  );
  return <StoryLayout item={item} sections={sections} footer={footer} />;
}

// ---------------------------------------------------------------- relocation and other exceptions

function RelocationStory({ item, decided, setDecided, onDecided, now }) {
  const row = item.relocation;
  const name = item.name;
  const who = firstName(name);
  const { busy, act } = useDecider(item, setDecided, onDecided);
  const stages = row.stages || [];
  const current = stages.find((s) => s.stage_number === row.current_approval_stage);
  const next = stages.find((s) => current && s.stage_number > current.stage_number);
  const msLeft = current?.sla_deadline_at ? new Date(current.sla_deadline_at).getTime() - now : null;
  const slaText = msLeft == null ? null : msLeft <= 0 ? 'SLA Breached' : `${Math.floor(msLeft / 3600000)}h ${Math.floor((msLeft % 3600000) / 60000)}m`;
  const sections = [
    <StorySection key="move" n={1} title="The move">
      <RelocationMoveDetails row={row} />
    </StorySection>,
    <StorySection key="route" n={2} title="Who decides">
      <RouteSteps items={relocationRouteItems(row, slaText, decided)} />
    </StorySection>,
  ];
  const footer = (
    <SimpleDecision
      name={name}
      busy={busy}
      decided={decided}
      approveLabel="Approve relocation"
      onApprove={(comment) =>
        act(
          () => reimbursementApi.approveRelocation(row.id, { comment }),
          (summary) => {
            const after = (summary?.stages || []).find((s) => s.stage_number === summary?.current_approval_stage);
            return summary?.status === 'APPROVED'
              ? { ok: true, pill: 'Fully approved', text: `Approved. ${item.ref} is fully approved, and ${who} has been told they can raise the claim.` }
              : { ok: true, pill: `Approved → ${after ? formatRole(after.required_role) : 'next stage'}`, text: `Approved. ${item.ref} has moved on to ${after ? formatRole(after.required_role) : 'the next stage'}.` };
          },
          `${item.ref} approved`,
        )
      }
      onReject={(reason) => act(() => reimbursementApi.rejectRelocation(row.id, { reason }), { ok: false, pill: 'Rejected', text: `Rejected. ${who} has been told why.` }, `${item.ref} rejected`)}
      hint={`${next ? `Approving passes it to ${formatRole(next.required_role)}.` : `Yours is the last stage: approving tells ${who} they can raise the claim.`} Rejecting ends the request.`}
    />
  );
  return <StoryLayout item={item} sections={sections} footer={footer} />;
}

function ExceptionStory({ item, decided, setDecided, onDecided, now }) {
  const exc = item.exception;
  const name = item.name;
  const { busy, act } = useDecider(item, setDecided, onDecided);
  const sections = [
    <TravelExceptionSection key="exc" n={1} exc={exc} name={name} />,
    <StorySection key="route" n={2} title="Who decides">
      <RouteSteps items={excRoute(exc, decided, now)} />
    </StorySection>,
  ];
  const footer = decided ? <OutcomeBox ok={decided.ok}>{decided.text}</OutcomeBox> : exceptionDecision(exc, name, busy, act, `Rejecting tells ${firstName(name)} why.`);
  return <StoryLayout item={item} sections={sections} footer={footer} />;
}

// ---------------------------------------------------------------- the window

const STORIES = { claim: ClaimStory, travel: TravelStory, change: ChangeStory, relocation: RelocationStory, exception: ExceptionStory };

/** Who is asking, then the numbered steps, then the decision kept at the bottom of the window. */
function StoryLayout({ item, sections, footer }) {
  return (
    <>
      <div className="flex-1 overflow-y-auto bg-slate-50 px-4 py-4 sm:px-6">
        <div className="mx-auto flex max-w-[880px] flex-col gap-3.5">
          <EmployeeCard card={item.card} name={item.name} levelCode={item.level} />
          {sections}
        </div>
      </div>
      <div className="shrink-0 border-t border-slate-200 bg-white px-4 py-3 shadow-[0_-6px_16px_-12px_rgba(15,23,42,0.25)] sm:px-6">
        <div className="mx-auto max-w-[880px]">{footer}</div>
      </div>
    </>
  );
}

export default function ApprovalReviewModal({ item, onClose, onDecided }) {
  useBodyScrollLock(true);
  const [decided, setDecided] = useState(item.decided || null);
  const [now, setNow] = useState(Date.now());
  const [ticket, setTicket] = useState(null);
  const Story = STORIES[item.kind] || ExceptionStory;

  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 60000);
    const onKey = (e) => e.key === 'Escape' && onClose();
    window.addEventListener('keydown', onKey);
    return () => {
      clearInterval(timer);
      window.removeEventListener('keydown', onKey);
    };
  }, [onClose]);

  const preview = {
    ticket: async (trip) => {
      try {
        const res = await reimbursementApi.travelTicketFileBlob(trip.desk_ticket_id);
        setTicket({ ticketId: trip.desk_ticket_id, blob: res.data, type: res.headers['content-type'] || '', name: `${trip.reference_id || trip.id}-ticket`, title: `${trip.from_city} → ${trip.to_city}` });
      } catch {
        // Nothing to show; the button stays for another try.
      }
    },
    evidence: async (claim) => {
      try {
        const res = await reimbursementApi.claimRelocationEvidenceBlob(claim.id);
        setTicket({ blob: res.data, type: res.headers['content-type'] || '', name: claim.relocation?.evidence_filename || 'relocation-approval', title: `${claim.relocation?.reference || 'Relocation'} · approval evidence` });
      } catch {
        // As above.
      }
    },
  };

  return createPortal(
    <div className="fixed inset-0 z-[95] grid place-items-center bg-slate-900/60 p-2 backdrop-blur-sm sm:p-4" onClick={onClose}>
      <div
        role="dialog"
        aria-modal="true"
        aria-label={`Review ${item.ref}`}
        className="flex h-[94vh] w-full max-w-[980px] flex-col overflow-hidden rounded-2xl bg-white shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex shrink-0 items-center justify-between gap-3 border-b border-slate-200 bg-white px-4 py-3 sm:px-6">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2 text-[12px] font-bold text-slate-500">
              <span className="rounded-full bg-brand/10 px-2 py-0.5 text-brand">{item.typeLabel || KIND_LABEL[item.kind]}</span>
              {item.hasException ? (
                <span className="inline-flex items-center gap-1 rounded-full bg-amber-100 px-2 py-0.5 text-amber-800">
                  <AlertTriangle size={11} /> Outside policy
                </span>
              ) : null}
              {item.waitingText ? <span className={item.overdue ? 'text-rose-700' : ''}>{item.waitingText}</span> : null}
            </div>
            <h2 className="m-0 mt-0.5 truncate text-lg font-extrabold text-ink">
              {item.ref} · {item.whatFor}
            </h2>
          </div>
          <button type="button" onClick={onClose} aria-label="Close" className="shrink-0 rounded-lg p-2 text-slate-400 hover:bg-slate-100 hover:text-slate-700">
            <X size={20} />
          </button>
        </div>
        <Story key={item.key} item={item} decided={decided} setDecided={setDecided} onDecided={onDecided} now={now} preview={preview} />
      </div>
      <TicketPreviewDrawer
        open={Boolean(ticket)}
        ticketId={ticket?.ticketId}
        onClose={() => setTicket(null)}
        blob={ticket?.blob}
        contentType={ticket?.type}
        filename={ticket?.name}
        title={ticket?.title}
      />
    </div>,
    document.body,
  );
}

