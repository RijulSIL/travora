import { Bus, Plane, TrainFront } from 'lucide-react';
import { useEffect, useState } from 'react';

import {
  ApprovalDetailGrid,
  daysFromToday,
  DecisionBox,
  DetailColumn,
  EYEBROW,
  FactGrid,
  firstName,
  Journey,
  Quote,
  RouteTimeline,
  slaRemaining,
  waitingOnYou,
} from '../approvals/ApprovalDetail';
import { reimbursementApi } from '../../services/reimbursementApi';
import { EditedByAdminNote } from '../admin/AdminEditParts';
import RequestTickets from './RequestTickets';
import { bookingModes, bookingSentence, bookingTitle, bookingWho } from './bookingStep';
import { companySegments, isMixed, selfSegments } from './legBooking';
import TravelPicksSummary from './TravelPicksSummary';
import TravellerId from './TravellerId';
import { formatDate, formatDatetime, formatRole } from '../../utils/formatters';

const MODE_ICONS = { FLIGHT: Plane, TRAIN: TrainFront, BUS: Bus };

const titleCase = (value) =>
  String(value || '')
    .split('_')
    .map((w) => w.charAt(0) + w.slice(1).toLowerCase())
    .join(' ');

/** Route items for a travel request: requested, any exception reviews, the configured approval
 * stages, then the Travel Desk booking. `decided` = this approver has just acted. */
export function travelRouteItems(request, chain, { employeeName, decided, now }) {
  const items = [
    {
      key: 'requested',
      state: 'done',
      title: `Requested by ${employeeName || 'the employee'}`,
      sub: request.requested_at ? formatDatetime(request.requested_at) : null,
    },
  ];
  const exc = request.exception;
  for (const s of (chain?.exception_stages || []).filter((x) => !exc || x.exception_request_id === exc.id)) {
    const title = `Exception review — ${formatRole(s.required_role)}`;
    if (s.status === 'APPROVED') {
      items.push({ key: `exc-${s.exception_request_id}-${s.required_role}`, state: 'done', title,
        sub: [`Approved${s.acted_by_name ? ` by ${s.acted_by_name}` : ''}`, s.acted_at ? formatDatetime(s.acted_at) : null].filter(Boolean).join(' · '),
        detail: s.comment });
    } else if (s.status === 'REJECTED') {
      items.push({ key: `exc-${s.exception_request_id}-${s.required_role}`, state: 'rejected', title,
        sub: `Rejected${s.acted_by_name ? ` by ${s.acted_by_name}` : ''}`, detail: s.comment });
    } else if (s.status === 'SLA_SKIPPED') {
      items.push({ key: `exc-${s.exception_request_id}-${s.required_role}`, state: 'skipped', title, sub: 'Passed on after the SLA was missed' });
    } else if (s.status === 'OVERRIDE_SKIPPED') {
      items.push({ key: `exc-${s.exception_request_id}-${s.required_role}`, state: 'skipped', title, sub: 'Skipped by an admin override', detail: s.comment });
    } else if (s.status === 'SKIPPED_ALREADY_APPROVED') {
      items.push({ key: `exc-${s.exception_request_id}-${s.required_role}`, state: 'skipped', title, sub: 'Skipped — the CEO already approved it earlier', detail: s.comment });
    } else if (s.status === 'PENDING') {
      items.push({ key: `exc-${s.exception_request_id}-${s.required_role}`, state: 'current', title,
        sub: s.pending_approver_names?.length ? `Waiting on ${s.pending_approver_names.join(', ')}` : 'Waiting on a decision' });
    } else {
      items.push({ key: `exc-${s.exception_request_id}-${s.required_role}`, state: 'todo', title, sub: 'Then' });
    }
  }

  const stages = chain?.stages || [];
  const rejected = request.status === 'REJECTED' || stages.some((s) => s.status === 'REJECTED');
  let upcoming = 0;
  for (const s of stages) {
    if (s.status === 'APPROVED') {
      items.push({ key: `stage-${s.stage_number}`, state: 'done', title: s.label,
        sub: [`Approved${s.decided_by_name ? ` by ${s.decided_by_name}` : ''}`, s.decided_at ? formatDatetime(s.decided_at) : null].filter(Boolean).join(' · '),
        detail: s.comment });
    } else if (s.status === 'REJECTED') {
      items.push({ key: `stage-${s.stage_number}`, state: 'rejected', title: s.label,
        sub: `Rejected${s.decided_by_name ? ` by ${s.decided_by_name}` : ''}`, detail: s.comment || request.rejection_reason });
    } else if (s.status === 'SLA_SKIPPED') {
      items.push({ key: `stage-${s.stage_number}`, state: 'skipped', title: s.label, sub: 'Passed on after the SLA was missed' });
    } else if (s.status === 'OVERRIDE_SKIPPED') {
      items.push({ key: `stage-${s.stage_number}`, state: 'skipped', title: s.label, sub: 'Skipped by an admin override', detail: s.comment });
    } else if (s.status === 'SKIPPED_ALREADY_APPROVED') {
      items.push({ key: `stage-${s.stage_number}`, state: 'skipped', title: s.label, sub: 'Skipped — the CEO already approved it earlier', detail: s.comment });
    } else if (s.status === 'PENDING') {
      const names = s.pending_approver_names?.length ? s.pending_approver_names.join(', ') : null;
      items.push({ key: `stage-${s.stage_number}`, state: 'current', title: s.label,
        sub: decided ? `Waiting on ${names || 'the next approver'}` : waitingOnYou(slaRemaining(s.sla_deadline_at, now)) });
    } else {
      upcoming += 1;
      items.push({ key: `stage-${s.stage_number}`, state: 'todo', title: s.label,
        sub: rejected ? 'Not reached' : upcoming === 1 ? 'Next' : 'Then' });
    }
  }

  const status = request.status;
  if (request.booked_by === 'SELF') {
    // The employee booked it: once approved they upload the tickets, which books it — no travel
    // desk step. (Requests raised before 23/11/2026 came with their tickets.)
    const who = employeeName || 'the employee';
    const attached = (request.segments || []).some((s) => s.ticket);
    items.push({
      key: 'self-booked',
      state: status === 'BOOKED' ? 'done' : status === 'APPROVED' ? 'current' : status === 'CANCELLED' ? 'cancelled' : 'todo',
      title: `Tickets from ${who}`,
      sub:
        status === 'BOOKED'
          ? 'Uploaded. The trip is booked'
          : status === 'APPROVED'
            ? `Waiting for ${who} to upload them`
            : rejected
              ? 'Not reached'
              : attached
                ? 'Attached. Booked once approved'
                : 'Uploaded once approved, which books the trip',
    });
    return items;
  }
  const underWay = status === 'APPROVED' || status === 'PARTIALLY_BOOKED';
  if (isMixed(request)) {
    // Some legs are the employee's to book (they upload those tickets), the rest the company's.
    const who = employeeName || 'the employee';
    const own = selfSegments(request);
    const theirsDone = own.every((s) => s.ticket);
    items.push({
      key: 'self-booked',
      state: status === 'BOOKED' || (underWay && theirsDone) ? 'done' : underWay ? 'current' : status === 'CANCELLED' ? 'cancelled' : 'todo',
      title: `Tickets from ${who}`,
      sub:
        status === 'BOOKED' || (underWay && theirsDone)
          ? `Uploaded for the ${own.length === 1 ? 'leg' : 'legs'} they book`
          : underWay
            ? `Waiting for ${who} to upload ${own.length === 1 ? 'one leg' : `${own.length} legs`}`
            : rejected
              ? 'Not reached'
              : `${own.length === 1 ? 'One leg' : `${own.length} legs`} they book themselves, uploaded once approved`,
    });
  }
  const companyLegs = companySegments(request);
  const companyDone = underWay && companyLegs.every((s) => s.ticket);
  // Approved, it goes straight out: flights to the flight agent, trains to the train agent, buses
  // to the Travel Desk (bookingStep).
  const modes = companyLegs.length ? companyLegs.map((s) => s.mode || request.travel_mode) : [request.travel_mode];
  items.push({
    key: 'desk',
    state: status === 'BOOKED' || companyDone ? 'done' : underWay ? 'current' : status === 'CANCELLED' ? 'cancelled' : 'todo',
    title: bookingTitle(modes),
    sub:
      status === 'BOOKED' || companyDone
        ? 'Booked'
        : status === 'APPROVED'
          ? `Waiting on ${bookingModes(modes).length > 1 ? 'the agents to book' : bookingWho(modes)}`
          : status === 'PARTIALLY_BOOKED'
            ? 'Booking in progress'
            : rejected
              ? 'Not reached'
              : `Last step: once approved, ${bookingSentence(modes)}`,
  });
  return items;
}

/**
 * A travel request in full, as its approvers see it: the journey (each leg on a multi-city trip),
 * dates and trip type, project and purpose, the traveller's ID, any tickets, their picks for each
 * leg and their notes. Pending approvals → Travel requests, and Admin → Stuck items.
 * `entitlementText`: what their policy level allows ("Impact level L4B; Eligible flight cabins: …").
 */
export function TravelTripDetails({ request, employeeName, entitlementText = null }) {
  const name = firstName(employeeName);
  const isMultiCity = request.trip_type === 'MULTI_CITY' && request.legs?.length > 0;
  const firstDate = isMultiCity ? request.legs[0].travel_date : request.travel_date;
  const ModeIcon = MODE_ICONS[request.travel_mode] || Plane;
  // Who books the tickets — chosen per leg, so on a trip booked both ways, which legs are whose.
  const own = selfSegments(request);
  const whoBooks = !own.length
    ? 'The company'
    : isMixed(request)
      ? `${name} books ${own.map((s) => s.label).join('; ')}; the company books the rest`
      : `${name}, themselves`;
  return (
    <>
      {isMultiCity ? (
        <div className="space-y-1.5">
          {request.legs.map((leg, i) => {
            const LegIcon = MODE_ICONS[leg.travel_mode || request.travel_mode] || Plane;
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
        <Journey from={request.from_city} to={request.to_city} icon={ModeIcon} />
      )}
      <FactGrid
        facts={[
          { label: 'Travel date', value: firstDate ? formatDate(firstDate) : null, hint: daysFromToday(firstDate) },
          { label: 'Return date', value: request.return_date ? formatDate(request.return_date) : null },
          { label: 'Trip type', value: request.trip_type ? titleCase(request.trip_type) : null },
          { label: 'Mode', value: isMultiCity ? null : request.travel_mode ? titleCase(request.travel_mode) : null },
          { label: 'Travel type', value: request.travel_type === 'PROJECT' ? 'Project' : 'Non-project' },
          { label: 'Project code', value: request.project_code },
          { label: 'Purpose', value: request.purpose },
          // An exception's copy of the trip has no legs' bookers: say nothing rather than guess.
          { label: 'Who books', value: request.segments || request.booked_by ? whoBooks : null },
        ]}
      />
      <EditedByAdminNote edits={request.admin_edits} />
      <TravellerId request={request} />
      <RequestTickets request={request} name={name} />
      <TravelPicksSummary request={request} name={name} />
      <Quote title={`Notes from ${name}`} text={request.notes} />
      {entitlementText ? (
        <div>
          <p className={EYEBROW}>Eligible for</p>
          <div className="mt-1.5 flex flex-wrap gap-1.5">
            {entitlementText
              .replace(/\.$/, '')
              .split(';')
              .map((part) => part.trim().replace('Eligible flight cabins:', 'Flights:').replace('Eligible train classes:', 'Trains:'))
              .filter(Boolean)
              .map((part) => (
                <span key={part} className="rounded-full bg-slate-100 px-2.5 py-1 text-xs font-semibold text-slate-700">
                  {part}
                </span>
              ))}
          </div>
        </div>
      ) : null}
    </>
  );
}

/**
 * Pending Approvals → Travel Requests: the opened row. The trip, the approval route, and this
 * approver's decision — same layout as the relocation and exception views.
 */
export default function TravelApprovalPanel({
  request,
  employeeName,
  comment,
  onCommentChange,
  rejecting,
  onRejectingChange,
  busy,
  decided,
  onApprove,
  onReject,
  now,
}) {
  const [chain, setChain] = useState(null);
  const name = firstName(employeeName);

  // Reloaded after a decision so the route shows the new state.
  useEffect(() => {
    let cancelled = false;
    reimbursementApi
      .travelRequestApprovalChain(request.id)
      .then((res) => {
        if (!cancelled) setChain(res.data);
      })
      .catch(() => {
        if (!cancelled) setChain({ stages: [], exception_stages: [] });
      });
    return () => {
      cancelled = true;
    };
  }, [request.id, decided]);

  const stages = chain?.stages || [];
  const current = stages.find((s) => s.status === 'PENDING');
  const next = stages.find((s) => current && s.stage_number > current.stage_number && s.status === 'NOT_STARTED');

  return (
    <ApprovalDetailGrid>
      <DetailColumn first title="The trip" label="Trip details">
        <TravelTripDetails request={request} employeeName={employeeName} />
      </DetailColumn>

      <DetailColumn title="Approval route">
        {chain ? (
          <RouteTimeline items={travelRouteItems(request, chain, { employeeName, decided, now })} />
        ) : (
          <p className={EYEBROW}>Loading the route…</p>
        )}
      </DetailColumn>

      <DetailColumn title="Your decision">
        <DecisionBox
          idPrefix={`travel-${request.id}`}
          name={employeeName}
          comment={comment}
          onCommentChange={onCommentChange}
          rejectMode={rejecting}
          onRejectModeChange={onRejectingChange}
          busy={busy}
          decided={decided}
          onApprove={onApprove}
          onReject={onReject}
          commentPlaceholder="e.g. Fine to go ahead"
          reasonPlaceholder="e.g. Please travel by train for this distance"
          hint={
            <>
              {!chain ? null : next ? (
                <>
                  Approving passes it to <b className="text-ink">{next.label}</b>.
                </>
              ) : request.booked_by === 'SELF' && (request.segments || []).some((s) => s.ticket) ? (
                <>Yours is the last approval: approving books the trip with the tickets {name} attached.</>
              ) : request.booked_by === 'SELF' ? (
                <>Yours is the last approval: approving asks {name} to upload their tickets, which books the trip.</>
              ) : isMixed(request) ? (
                <>Yours is the last approval: approving sends the company&apos;s legs for booking and asks {name} to upload the tickets for theirs.</>
              ) : (
                <>Yours is the last approval: once approved, {bookingSentence(companySegments(request).map((s) => s.mode || request.travel_mode))}.</>
              )}{' '}
              Rejecting ends the request and tells {name} why.
            </>
          }
        />
      </DetailColumn>
    </ApprovalDetailGrid>
  );
}
