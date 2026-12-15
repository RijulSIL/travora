import { ApprovalDetailGrid, DecisionBox, DetailColumn, FactGrid, firstName, Quote, RouteTimeline, slaRemaining, waitingOnYou } from '../approvals/ApprovalDetail';
import { formatDatetime, formatRole } from '../../utils/formatters';
import { ChangeDiffList } from './TripChangeHistory';
import { travelRef } from './travelRequestView';
import { AIR_ALREADY_APPROVED } from './tripChange';

/*
 * Pending Approvals → Travel requests, a change to an approved or booked trip (travel_change_service):
 * the change (each leg before → after, and what happens to its ticket), its approval route, and this
 * approver's decision — the same three columns as a travel request's.
 */

const titleCase = (value) =>
  String(value || '')
    .split('_')
    .map((w) => w.charAt(0) + w.slice(1).toLowerCase())
    .join(' ');

/** The earliest day a change touches (a leg it changes, removes or adds), for sorting and the date box. */
export function changeFirstDay(change) {
  const days = [];
  (change?.diff || []).forEach((e) => {
    if (e.kind === 'KEEP') return;
    [e.old, e.new].forEach((leg) => {
      if (leg?.travel_date) days.push(String(leg.travel_date).slice(0, 10));
    });
  });
  days.sort();
  return days[0] || change?.legs?.[0]?.travel_date || null;
}

/** The trip's route once changed, for the queue row: stops and modes. */
export function changeShape(change) {
  const legs = change?.legs || [];
  if (!legs.length) return { stops: [], modes: [] };
  return { stops: [legs[0].from_city, ...legs.map((l) => l.to_city)], modes: legs.map((l) => l.mode) };
}

/** Route items for a change: asked, any exception review, its approval steps, then the trip updated. */
export function changeRouteItems(change, { decided = null, now = Date.now() } = {}) {
  const items = [
    {
      key: 'asked',
      state: 'done',
      title: `Asked by ${change.employee_name || 'the employee'}`,
      sub: change.created_at ? formatDatetime(change.created_at) : null,
    },
  ];
  (change.exception?.steps || []).forEach((s, i) => {
    const key = `exc-${i}`;
    const title = `Exception review — ${formatRole(s.required_role)}`;
    if (s.status === 'APPROVED') {
      items.push({ key, state: 'done', title, sub: [`Approved${s.acted_by_name ? ` by ${s.acted_by_name}` : ''}`, s.acted_at ? formatDatetime(s.acted_at) : null].filter(Boolean).join(' · '), detail: s.comment });
    } else if (s.status === 'REJECTED') {
      items.push({ key, state: 'rejected', title, sub: `Rejected${s.acted_by_name ? ` by ${s.acted_by_name}` : ''}`, detail: s.comment });
    } else if (s.status === 'CANCELLED') {
      items.push({ key, state: 'cancelled', title, sub: 'Not needed any more' });
    } else if (s.status === 'SLA_SKIPPED' || s.status === 'OVERRIDE_SKIPPED' || s.status === 'SKIPPED_ALREADY_APPROVED') {
      items.push({ key, state: 'skipped', title, sub: 'Skipped', detail: s.comment });
    } else if (s.status === 'PENDING') {
      items.push({ key, state: 'current', title, sub: s.pending_approver_names?.length ? `Waiting on ${s.pending_approver_names.join(', ')}` : 'Waiting on a decision' });
    } else {
      items.push({ key, state: 'todo', title, sub: 'Then' });
    }
  });
  const stages = change.stages || [];
  const ended = ['REJECTED', 'WITHDRAWN', 'CANCELLED'].includes(change.status);
  let upcoming = 0;
  stages.forEach((s) => {
    const key = `stage-${s.stage_number}`;
    if (s.status === 'APPROVED') {
      items.push({ key, state: 'done', title: s.label, sub: [`Approved${s.decided_by_name ? ` by ${s.decided_by_name}` : ''}`, s.decided_at ? formatDatetime(s.decided_at) : null].filter(Boolean).join(' · '), detail: s.comment });
    } else if (s.status === 'REJECTED') {
      items.push({ key, state: 'rejected', title: s.label, sub: `Rejected${s.decided_by_name ? ` by ${s.decided_by_name}` : ''}`, detail: s.comment || change.rejection_reason });
    } else if (s.status === 'SLA_SKIPPED') {
      items.push({ key, state: 'skipped', title: s.label, sub: 'Passed on after the SLA was missed' });
    } else if (s.status === 'OVERRIDE_SKIPPED') {
      items.push({ key, state: 'skipped', title: s.label, sub: 'Skipped by an admin override', detail: s.comment });
    } else if (s.status === 'SKIPPED_ALREADY_APPROVED') {
      items.push({ key, state: 'skipped', title: s.label, sub: 'Skipped — the CEO already approved it earlier', detail: s.comment });
    } else if (s.status === 'WITHDRAWN') {
      items.push({ key, state: 'cancelled', title: s.label, sub: change.status === 'WITHDRAWN' ? 'Withdrawn by the employee' : 'Not needed any more' });
    } else if (s.status === 'PENDING') {
      const names = s.pending_approver_names?.length ? s.pending_approver_names.join(', ') : null;
      items.push({ key, state: 'current', title: s.label, sub: decided ? `Waiting on ${names || 'the next approver'}` : waitingOnYou(slaRemaining(s.sla_deadline_at, now)) });
    } else {
      upcoming += 1;
      items.push({ key, state: 'todo', title: s.label, sub: ended ? 'Not reached' : upcoming === 1 ? 'Next' : 'Then' });
    }
  });
  items.push({
    key: 'applied',
    state: change.status === 'APPROVED' ? 'done' : ended ? 'cancelled' : 'todo',
    title: `${change.trip_reference || travelRef(change.travel_request_id)} updated`,
    sub:
      change.status === 'APPROVED'
        ? `Changed${change.applied_at ? ` ${formatDatetime(change.applied_at)}` : ''}. Whoever books each leg was told what to cancel, reschedule or book`
        : ended
          ? 'The trip stayed as it was'
          : 'Once approved: tickets are cancelled, rescheduled or booked as changed',
  });
  return items;
}

/** How far ahead of travel the change was asked: "Asked 3 days before travel". */
function noticeText(days) {
  if (days == null) return null;
  if (days < 0) return 'After the trip started';
  if (days === 0) return 'On the day of travel';
  return `${days} day${days === 1 ? '' : 's'} before travel`;
}

/** The change in full (the first column): the trip, how far ahead it was asked, each leg before →
 * after and the reason. Pending Approvals and All Requests (with the override, or on its own). */
export function TravelChangeDetails({ change }) {
  const name = firstName(change.employee_name);
  const trip = change.trip || {};
  return (
    <>
      <FactGrid
        facts={[
          { label: 'Trip', value: change.trip_reference },
          { label: 'Asked', value: noticeText(change.days_before_travel) },
          { label: 'Purpose', value: trip.purpose },
          { label: 'Travel type', value: trip.travel_type === 'PROJECT' ? 'Project' : trip.travel_type ? 'Non-project' : null },
          { label: 'Project code', value: trip.project_code },
          { label: 'Trip status', value: trip.status ? titleCase(trip.status) : null },
        ]}
      />
      {(change.diff || []).some((e) => e.air_travel === AIR_ALREADY_APPROVED) ? (
        <p className="rounded-[10px] border border-sky-200 bg-sky-50 px-3 py-2 text-[12px] text-sky-950">
          <b>This change adds or changes a flight.</b> Air travel is already approved for {change.trip_reference || 'this trip'}, so no exception was raised. The
          flights are highlighted below.
        </p>
      ) : null}
      <ChangeDiffList diff={change.diff} viewer="approver" />
      <Quote title={`Why ${name} wants to change it`} text={change.reason} />
    </>
  );
}

export default function TravelChangeApprovalPanel({ change, comment, onCommentChange, rejecting, onRejectingChange, busy, decided, onApprove, onReject, now }) {
  const name = firstName(change.employee_name);
  const stages = change.stages || [];
  const current = stages.find((s) => s.status === 'PENDING');
  const next = stages.find((s) => current && s.stage_number > current.stage_number && s.status === 'NOT_STARTED');
  return (
    <ApprovalDetailGrid>
      <DetailColumn first title="The change" label="Change details">
        <TravelChangeDetails change={change} />
      </DetailColumn>

      <DetailColumn title="Approval route">
        <RouteTimeline items={changeRouteItems(change, { decided, now })} />
      </DetailColumn>

      <DetailColumn title="Your decision">
        <DecisionBox
          idPrefix={`travel-change-${change.id}`}
          name={change.employee_name}
          comment={comment}
          onCommentChange={onCommentChange}
          rejectMode={rejecting}
          onRejectModeChange={onRejectingChange}
          busy={busy}
          decided={decided}
          onApprove={onApprove}
          onReject={onReject}
          rejectLabel="Reject change"
          commentPlaceholder="e.g. Fine to move it"
          reasonPlaceholder="e.g. Please keep the original dates"
          hint={
            <>
              {next ? (
                <>
                  Approving passes it to <b className="text-ink">{next.label}</b>.
                </>
              ) : (
                <>Yours is the last approval: approving changes the trip, and whoever books each leg is told what to cancel, reschedule or book.</>
              )}{' '}
              Rejecting leaves the trip as it is and tells {name} why.
            </>
          }
        />
      </DetailColumn>
    </ApprovalDetailGrid>
  );
}
