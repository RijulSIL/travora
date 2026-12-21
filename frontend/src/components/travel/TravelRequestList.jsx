import { AlertTriangle, Bus, Check, ChevronDown, FileText, Paperclip, Plane, TrainFront, X } from 'lucide-react';

import { formatDate, formatDatetime } from '../../utils/formatters';
import { EditedByAdminNote } from '../admin/AdminEditParts';
import { RouteTimeline } from '../approvals/ApprovalDetail';
import { DateBox, dayOf, shortDate, today, weekdayDate } from '../home/HomeParts';
import { travelRouteItems } from './TravelApprovalPanel';
import { segmentBooker } from './legBooking';
import { sameTicketPeers } from './sharedTicket';
import TravellerId from './TravellerId';
import TripChangeHistory from './TripChangeHistory';
import { issueStatus } from './tripChange';
import { busTypesText, journeyLines, leaveWindowsText, MODE_NAME, pickedOptions, RANK, requestBanner, travelRef } from './travelRequestView';

/*
 * The employee's Travel Requests page: one line per request (calendar date, route, where it
 * stands, row actions), its opened view (status banner, the trip, and the approval route), and
 * one line per booked trip for the My trips view.
 */

const MODE_ICON = { FLIGHT: Plane, TRAIN: TrainFront, BUS: Bus };
const PILL = {
  ok: 'bg-emerald-50 text-emerald-700',
  amber: 'bg-amber-50 text-amber-700',
  rose: 'bg-rose-50 text-rose-700',
  slate: 'bg-slate-100 text-slate-500',
  sky: 'bg-sky-50 text-sky-700',
};
const BANNER = {
  amber: 'border-amber-200 bg-amber-50 text-amber-900',
  ok: 'border-emerald-200 bg-emerald-50 text-emerald-900',
  rose: 'border-rose-200 bg-rose-50 text-rose-900',
  slate: 'border-slate-200 bg-slate-100 text-slate-700',
  sky: 'border-sky-200 bg-sky-50 text-sky-900',
};
const EYEBROW = 'mb-2 text-[10.5px] font-extrabold uppercase tracking-[0.07em] text-slate-400';
const cap = (s) => (s ? s.charAt(0).toUpperCase() + s.slice(1) : s);

export function ModeIcons({ modes, size = 13 }) {
  return modes.map((m) => {
    const Icon = MODE_ICON[m] || FileText;
    return <Icon key={m} size={size} className="flex-none" aria-hidden="true" />;
  });
}

function Route({ cities, roundTrip = false }) {
  return (
    <div className="truncate text-[13.5px] font-extrabold text-ink" title={cities.join(' → ')}>
      {cities.map((c, i) => (
        <span key={`${c}-${i}`}>
          {i ? <span className="mx-0.5 font-semibold text-slate-400"> → </span> : null}
          {c}
        </span>
      ))}
      {roundTrip ? <span className="ml-1 font-semibold text-slate-400">⇄</span> : null}
    </div>
  );
}

/** A booked trip the Travel Desk cancelled: greyed, struck through, no buttons, doesn't open. */
function CancelledRow({ date, route, sub, refLabel }) {
  return (
    <div
      aria-label={`${route.join(' to ')}, cancelled`}
      className="grid cursor-default grid-cols-[48px_minmax(0,1fr)] items-center gap-x-3.5 gap-y-2 border-t border-slate-100 bg-slate-50/70 px-4 py-[11px] first:border-t-0 md:grid-cols-[48px_minmax(0,1.5fr)_minmax(0,1.3fr)_210px_18px]"
    >
      <div className="row-span-2 self-start opacity-50 grayscale md:row-span-1 md:self-center">
        {date ? <DateBox date={date} /> : <div className="flex h-[58px] w-12 items-center justify-center rounded-[10px] border border-slate-200 text-slate-400">—</div>}
      </div>
      <div className="min-w-0 text-slate-400">
        <div className="truncate text-[13.5px] font-extrabold line-through decoration-slate-400" title={route.join(' → ')}>
          {route.join(' → ')}
        </div>
        <div className="mt-0.5 flex min-w-0 items-center gap-1.5 text-xs">
          <span className="truncate line-through decoration-slate-300">{sub}</span>
          {refLabel ? <span className="whitespace-nowrap rounded-md bg-slate-100 px-1.5 font-mono text-[10.5px] font-semibold text-slate-400">{refLabel}</span> : null}
        </div>
      </div>
      <div className="col-start-2 flex min-w-0 flex-col gap-[3px] md:col-start-auto">
        <span className="self-start whitespace-nowrap rounded-full bg-slate-200 px-2 py-0.5 text-[11px] font-bold text-slate-600">Cancelled</span>
        <span className="truncate text-xs text-slate-400">Cancelled by the travel desk</span>
      </div>
    </div>
  );
}

/** One line per request. `actions` are its buttons (they stop the click from opening the row). */
export function TravelRequestRow({ request, view, open, onToggle, actions }) {
  if (view.cancelledBooking) {
    const sub = [view.modes.map((m) => MODE_NAME[m] || m).join(' · '), cap(request.purpose)].filter(Boolean).join(' · ');
    return <CancelledRow date={view.start} route={view.route} sub={sub} refLabel={travelRef(request.id, request.reference)} />;
  }
  const { start, end } = view;
  const isToday = start && start.getTime() === today().getTime();
  const bits = [
    view.modes.map((m) => MODE_NAME[m] || m).join(' · '),
    request.trip_type === 'MULTI_CITY' && start && end ? `${(request.segments || request.legs || []).length} legs · ${shortDate(start)}–${shortDate(end)}` : null,
    request.trip_type === 'ROUND_TRIP' && end && start && end > start ? `back ${shortDate(end)}` : null,
    isToday ? 'Today' : null,
    cap(request.purpose),
  ].filter(Boolean);
  const note = view.stale
    ? { text: `Trip date passed${view.note ? ` · ${view.note}` : ''}`, warn: true }
    : view.claim
      ? { text: view.claim.text, warn: !view.claim.closed }
      : view.note
        ? { text: view.note, warn: false }
        : null;

  return (
    <div
      role="button"
      tabIndex={0}
      aria-expanded={open}
      onClick={(e) => {
        if (e.target.closest('button, a')) return;
        onToggle();
      }}
      onKeyDown={(e) => {
        if (e.key === 'Enter' && e.target === e.currentTarget) onToggle();
      }}
      className={`grid cursor-pointer grid-cols-[48px_minmax(0,1fr)_18px] items-center gap-x-3.5 gap-y-2 border-t border-slate-100 px-4 py-[11px] first:border-t-0 focus-visible:outline focus-visible:outline-2 focus-visible:outline-brand md:grid-cols-[48px_minmax(0,1.5fr)_minmax(0,1.3fr)_210px_18px] ${
        open ? 'bg-[#f7faf9]' : 'hover:bg-[#fbfdfc]'
      }`}
    >
      <div className={`row-span-3 self-start md:row-span-1 md:self-center ${view.bucket === 'cancelled' ? 'opacity-55' : ''}`}>
        {start ? (
          <DateBox date={start} now={view.onNow} />
        ) : (
          <div className="flex h-[58px] w-12 items-center justify-center rounded-[10px] border border-slate-200 text-slate-400">—</div>
        )}
      </div>
      <div className="min-w-0">
        <Route cities={view.route} roundTrip={request.trip_type === 'ROUND_TRIP'} />
        <div className="mt-0.5 flex min-w-0 items-center gap-1.5 text-xs text-slate-500">
          <ModeIcons modes={view.modes} />
          <span className="truncate">{bits.join(' · ')}</span>
          {view.onNow && end > start ? <span className="whitespace-nowrap rounded-md bg-brand/10 px-1.5 text-[10.5px] font-bold text-brand">On now</span> : null}
          <span className="whitespace-nowrap rounded-md bg-slate-100 px-1.5 font-mono text-[10.5px] font-semibold text-slate-500">{travelRef(request.id, request.reference)}</span>
          {request.open_change ? (
            <span className="whitespace-nowrap rounded-md bg-amber-50 px-1.5 text-[10.5px] font-bold text-amber-800">Change {request.open_change.change_number} waiting</span>
          ) : null}
          {request.issue?.status === 'OPEN' ? (
            <span className="whitespace-nowrap rounded-md bg-amber-50 px-1.5 text-[10.5px] font-bold text-amber-800">Issue reported</span>
          ) : request.issue?.status === 'REOPENED' ? (
            <span className="whitespace-nowrap rounded-md bg-sky-50 px-1.5 text-[10.5px] font-bold text-sky-800">Reopened for a change</span>
          ) : null}
        </div>
      </div>
      <ChevronDown
        size={16}
        className={`col-start-3 row-start-1 justify-self-end text-slate-400 transition-transform md:order-last md:col-start-auto md:row-start-auto ${open ? 'rotate-180' : ''}`}
        aria-hidden="true"
      />
      <div className="col-span-2 flex min-w-0 flex-col gap-[3px] md:col-span-1">
        <span className={`self-start whitespace-nowrap rounded-full px-2 py-0.5 text-[11px] font-bold ${PILL[view.tone]}`}>{view.pill}</span>
        {note ? (
          <span className={`truncate text-xs ${note.warn ? 'font-semibold text-amber-700' : 'text-slate-500'}`} title={note.text}>
            {note.text}
          </span>
        ) : null}
      </div>
      <div className="col-span-2 flex flex-wrap items-center justify-start gap-1.5 md:col-span-1 md:justify-end">{actions}</div>
    </div>
  );
}

/** What the traveler chose for a leg when requesting (TravelRequest.leg_picks). */
function PickLine({ pick }) {
  if (!pick) return null;
  const options = pickedOptions(pick);
  const when = leaveWindowsText(pick.time_windows);
  const wanted = when ? <span className="block text-[11px] text-slate-500">Wanted to leave {when}</span> : null;
  if (pick.choice === 'bus' || pick.choice === 'times') {
    return (
      <span className="mt-0.5 block text-[11.5px] text-slate-600">
        You asked for:{' '}
        <b className="text-ink">{pick.choice === 'times' ? 'Any train in your class' : busTypesText(pick.bus_types) || 'Any bus'}</b>
        {journeyLines(pick).map((line) => (
          <span key={line} className="block text-[11px] text-slate-500">
            {line}
          </span>
        ))}
      </span>
    );
  }
  if (pick.choice === 'own') {
    return (
      <span className="mt-0.5 block text-[11.5px] text-slate-600">
        You asked for: <span className="font-semibold text-ink">“{pick.note}”</span>
        {wanted}
      </span>
    );
  }
  if (!options.length) return null;
  const line = (o) => (
    <>
      <b className="text-ink">{[o.name || o.operator, o.number].filter(Boolean).join(' ')}</b>
      {' · '}
      <span className="tabular-nums">
        {o.depart_time} → {o.arrive_time}
      </span>
      {o.travel_class ? ` · ${o.travel_class}` : ''}
      {o.fare_inr ? ` · ~₹${Number(o.fare_inr).toLocaleString('en-IN')}` : ''}
    </>
  );
  if (options.length === 1) {
    return (
      <span className="mt-0.5 block text-[11.5px] text-slate-600">
        Your pick: {line(options[0])}
        {wanted}
      </span>
    );
  }
  // Up to three flights, best first: the agent books the first one available.
  return (
    <span className="mt-0.5 block text-[11.5px] text-slate-600">
      Your picks, best first:
      {options.map((o, i) => (
        <span key={`${o.number}-${o.depart_time}-${i}`} className="block">
          <span className="font-bold text-brand">{RANK[i]}</span> {line(o)}
        </span>
      ))}
      {wanted}
    </span>
  );
}

/**
 * The opened request: banner, then the trip (left) and the approval route (right), then its
 * changes (if it has any). `onChangesChanged`: after the traveller withdraws a change;
 * `changesKey`: load its changes again when it changes.
 */
const ISSUE_TONE = {
  amber: 'border-amber-200 bg-amber-50 text-amber-900',
  sky: 'border-sky-200 bg-sky-50 text-sky-900',
  emerald: 'border-emerald-200 bg-emerald-50 text-emerald-900',
  slate: 'border-slate-200 bg-slate-50 text-slate-700',
};

/** The issue the traveller reported on this trip and where it stands (trip_issue_service). */
function TripIssueNote({ issue }) {
  const status = issueStatus(issue);
  if (!status) return null;
  return (
    <div className={`mb-3 rounded-[11px] border px-3 py-2 text-[12.5px] leading-relaxed ${ISSUE_TONE[status.tone]}`}>
      <b>{status.label}</b>
      {issue.created_at ? <span className="opacity-75"> · {formatDate(issue.created_at)}</span> : null}. {status.text}
      <span className="mt-1 block opacity-90">You wrote: “{issue.description}”</span>
      {issue.admin_note ? <span className="mt-0.5 block font-semibold">IT Admin: “{issue.admin_note}”</span> : null}
    </div>
  );
}

export function TravelRequestDetail({ request, view, chain, onViewTicket, onViewDocument, footer, onChangesChanged, changesKey }) {
  const banner = requestBanner(request, view);
  const BannerIcon = banner.tone === 'ok' ? Check : banner.tone === 'rose' ? X : AlertTriangle;
  const segs = request.segments || [];
  // Legs on one ticket (a round trip is often one).
  const sharedPeers = sameTicketPeers(segs);
  const documents = request.supporting_documents || [];
  const facts = [
    ['Purpose', cap(request.purpose)],
    ['Travel type', `${request.travel_type === 'PROJECT' ? 'Project' : 'Non-project'}${request.project_code ? ` · ${request.project_code}` : ''}`],
    ['Requested', request.requested_at ? formatDate(request.requested_at) : null],
  ].filter((f) => f[1]);
  const routeItems = travelRouteItems(request, chain, { employeeName: 'you', decided: true, now: Date.now() });

  return (
    <div className="border-t border-slate-100 bg-[#fbfcfc] px-4 pb-4 pt-3.5 md:pl-[78px]">
      <div className={`mb-3 flex items-start gap-2.5 rounded-[11px] border px-3 py-2.5 text-[12.5px] ${BANNER[banner.tone]}`}>
        <BannerIcon size={16} className="mt-px flex-none" />
        <div>
          <b className="block text-[13px]">{banner.title}</b>
          {banner.text}
        </div>
      </div>
      <EditedByAdminNote edits={request.admin_edits} className="mb-3" />
      {request.open_change ? (
        <div className="mb-3 rounded-[11px] border border-amber-200 bg-amber-50 px-3 py-2 text-[12.5px] text-amber-900">
          <b>Change {request.open_change.change_number} is waiting for approval.</b> Until it’s approved, the trip and its tickets below stay as they are.
        </div>
      ) : null}
      <TripIssueNote issue={request.issue} />
      <div className="grid gap-4 md:grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)]">
        <div className="min-w-0">
          <p className={EYEBROW}>Trip{segs.length > 1 ? ` · ${segs.length} legs` : ''}</p>
          <div className="mb-3.5 flex flex-col gap-1.5">
            {segs.map((s) => {
              const Icon = MODE_ICON[s.mode || request.travel_mode] || FileText;
              const d = dayOf(s.travel_date);
              return (
                <div key={s.seq} className="grid grid-cols-[26px_minmax(0,1fr)_auto] items-center gap-2.5 rounded-[10px] border border-slate-200 bg-white px-2.5 py-2">
                  <span className="flex h-[26px] w-[26px] items-center justify-center rounded-lg bg-slate-100 text-slate-500">
                    <Icon size={14} />
                  </span>
                  <div className="min-w-0">
                    <b className="block truncate text-[12.5px] text-ink">
                      {cap(s.from_city)} → {cap(s.to_city)}
                    </b>
                    <span className="text-[11.5px] text-slate-500">
                      {MODE_NAME[s.mode || request.travel_mode] || s.mode}
                      {d ? ` · ${weekdayDate(d)}` : ''}
                      {view.mixed ? ` · ${segmentBooker(s, request) === 'SELF' ? 'booked by you' : 'booked by the company'}` : ''}
                      {sharedPeers.get(s.seq) ? ` · same ticket as ${sharedPeers.get(s.seq).map((o) => `${cap(o.from_city)} → ${cap(o.to_city)}`).join(', ')}` : ''}
                    </span>
                    <PickLine pick={(request.leg_picks || []).find((p) => p.seq === s.seq)} />
                  </div>
                  {s.ticket ? (
                    <button
                      type="button"
                      onClick={() => onViewTicket(s.ticket, `Ticket · ${s.label}`)}
                      className="inline-flex h-7 max-w-[190px] items-center gap-1 rounded-lg border border-emerald-200 bg-white px-2.5 text-[11.5px] font-bold text-emerald-700 hover:bg-emerald-50"
                    >
                      <Check size={12} className="flex-none" />
                      <span className="truncate">Ticket{s.ticket.pnr_or_booking_ref ? ` · PNR ${s.ticket.pnr_or_booking_ref}` : ''}</span>
                    </button>
                  ) : ['APPROVED', 'PARTIALLY_BOOKED'].includes(request.status) ? (
                    <span className="whitespace-nowrap rounded-full bg-slate-100 px-2 py-0.5 text-[11px] font-bold text-slate-500">
                      {segmentBooker(s, request) === 'SELF' ? 'Ticket to upload' : 'Ticket pending'}
                    </span>
                  ) : null}
                </div>
              );
            })}
          </div>

          <div className="mb-3.5 grid grid-cols-2 gap-2 sm:grid-cols-3">
            {facts.map(([k, v]) => (
              <div key={k} className="min-w-0 rounded-[10px] border border-slate-200 bg-white px-2.5 py-[7px]">
                <div className="text-[10.5px] font-semibold text-slate-500">{k}</div>
                <div className="break-words text-[12.5px] font-extrabold text-ink">{v}</div>
              </div>
            ))}
          </div>

          {documents.length ? (
            <>
              <p className={EYEBROW}>Additional documents from the travel desk</p>
              <div className="mb-3.5 flex flex-col gap-1">
                {documents.map((doc) => (
                  <DocButton key={doc.id} doc={doc} onOpen={onViewDocument} />
                ))}
              </div>
            </>
          ) : null}

          {request.id_name ? (
            <div className="mb-3.5">
              <TravellerId request={request} compact />
            </div>
          ) : null}
          {request.notes ? <Quote label="Your notes" text={request.notes} /> : null}
          {request.exception?.description ? <Quote label="Why you asked for an exception" text={request.exception.description} warn /> : null}
          {request.exception?.decision_comment ? <Quote label="Decision comment" text={request.exception.decision_comment} warn /> : null}
        </div>
        <div className="min-w-0">
          <p className={EYEBROW}>Approval route</p>
          {chain === undefined ? <p className="text-xs text-slate-500">Loading…</p> : <RouteTimeline items={routeItems} />}
        </div>
      </div>
      {request.changes_count || request.open_change ? (
        <div className="mb-3 mt-1">
          <TripChangeHistory requestId={request.id} viewer="traveller" onChanged={onChangesChanged} refreshKey={changesKey} />
        </div>
      ) : null}
      {footer ? <div className="mt-1 flex flex-wrap justify-end gap-2">{footer}</div> : null}
    </div>
  );
}

function Quote({ label, text, warn = false }) {
  return (
    <div className={`mb-2.5 rounded-lg border border-l-[3px] border-slate-200 bg-white px-2.5 py-2 text-[12.5px] text-slate-700 ${warn ? 'border-l-amber-500' : 'border-l-slate-400'}`}>
      <span className="mb-0.5 block text-[10.5px] font-extrabold uppercase tracking-[0.06em] text-slate-400">{label}</span>
      <span className="whitespace-pre-wrap break-words">{text}</span>
    </div>
  );
}

function DocButton({ doc, onOpen }) {
  return (
    <button
      type="button"
      onClick={() => onOpen(doc)}
      className="mt-1 inline-flex max-w-full items-center gap-1.5 text-left text-[11.5px] font-bold text-brand hover:underline"
    >
      <Paperclip size={12} className="flex-none" />
      <span className="truncate">{doc.description || doc.original_filename || 'Document'}</span>
    </button>
  );
}

/** "Impact level L6C; Eligible flight cabins: ECONOMY; Eligible train classes: 3AC, CC, SL." as chips.
 * Anything that doesn't follow that shape is shown as the plain sentence. */
export function EntitlementChips({ text }) {
  const parts = String(text || '').replace(/\.$/, '').split(';').map((p) => p.trim()).filter(Boolean);
  const level = parts.find((p) => /^impact level/i.test(p));
  const flights = parts.find((p) => /flight/i.test(p) && p.includes(':'));
  const trains = parts.find((p) => /train/i.test(p) && p.includes(':'));
  const values = (p) =>
    p
      .split(':')
      .slice(1)
      .join(':')
      .split(',')
      .map((v) => v.trim())
      .map((v) => (/^[A-Z]+$/.test(v) && v.length > 3 ? cap(v.toLowerCase()) : v))
      .join(', ');
  if (!flights && !trains) return <p className="text-xs text-slate-500">{text}</p>;
  const chip = 'inline-flex items-center gap-1.5 rounded-full border border-slate-200 bg-white px-2.5 py-[3px] font-semibold text-slate-700';
  return (
    <div className="flex flex-wrap items-center gap-1.5 text-xs text-slate-500">
      You can book{level ? ` (level ${level.replace(/^impact level\s*/i, '')})` : ''}:
      {flights ? (
        <span className={chip}>
          <Plane size={12} /> Flights: <b className="text-ink">{values(flights)}</b>
        </span>
      ) : null}
      {trains ? (
        <span className={chip}>
          <TrainFront size={12} /> Trains: <b className="text-ink">{values(trains)}</b>
        </span>
      ) : null}
    </div>
  );
}

/** One booked trip (My trips): the ticket, and whether it's been claimed. Clicking it (anywhere
 * but its buttons) opens TripDetail below it. */
export function TripRow({ trip, claim, actions, open, onToggle }) {
  const d = dayOf(trip.travel_date);
  const Icon = MODE_ICON[trip.mode] || FileText;
  if (trip.status === 'CANCELLED') {
    const sub = [MODE_NAME[trip.mode] || trip.mode, trip.provider, trip.reference_id].filter(Boolean).join(' · ');
    return (
      <CancelledRow
        date={d}
        route={[cap(trip.from_city), cap(trip.to_city)]}
        sub={sub}
        refLabel={trip.travel_request_id ? travelRef(trip.travel_request_id, trip.travel_request_reference) : null}
      />
    );
  }
  return (
    <div
      role="button"
      tabIndex={0}
      aria-expanded={open}
      onClick={(e) => {
        if (e.target.closest('button, a')) return;
        onToggle();
      }}
      onKeyDown={(e) => {
        if (e.key === 'Enter' && e.target === e.currentTarget) onToggle();
      }}
      className={`grid cursor-pointer grid-cols-[48px_minmax(0,1fr)_18px] items-center gap-x-3.5 gap-y-2 border-t border-slate-100 px-4 py-[11px] first:border-t-0 focus-visible:outline focus-visible:outline-2 focus-visible:outline-brand md:grid-cols-[48px_minmax(0,1.4fr)_minmax(0,1.2fr)_210px_18px] ${
        open ? 'bg-[#f7faf9]' : 'hover:bg-[#fbfdfc]'
      }`}
    >
      <div className="row-span-3 self-start md:row-span-1 md:self-center">{d ? <DateBox date={d} /> : null}</div>
      <div className="min-w-0">
        <Route cities={[cap(trip.from_city), cap(trip.to_city)]} />
        <div className="mt-0.5 flex min-w-0 items-center gap-1.5 text-xs text-slate-500">
          <Icon size={13} className="flex-none" />
          <span className="truncate">
            {[MODE_NAME[trip.mode] || trip.mode, trip.provider, trip.reference_id, trip.booked_by_travel_desk ? 'booked by the travel desk' : null].filter(Boolean).join(' · ')}
          </span>
          {trip.travel_request_id ? (
            <span className="whitespace-nowrap rounded-md bg-slate-100 px-1.5 font-mono text-[10.5px] font-semibold text-slate-500">{travelRef(trip.travel_request_id, trip.travel_request_reference)}</span>
          ) : null}
        </div>
      </div>
      <ChevronDown
        size={16}
        className={`col-start-3 row-start-1 justify-self-end text-slate-400 transition-transform md:order-last md:col-start-auto md:row-start-auto ${open ? 'rotate-180' : ''}`}
        aria-hidden="true"
      />
      <div className="col-span-2 flex min-w-0 flex-col gap-[3px] md:col-span-1">
        <span className={`self-start whitespace-nowrap rounded-full px-2 py-0.5 text-[11px] font-bold ${claim.claimed ? PILL.ok : claim.open ? PILL.amber : PILL.slate}`}>
          {claim.claimed ? 'On a claim' : claim.open ? 'Not claimed yet' : 'Not claimed'}
        </span>
        {claim.text ? <span className={`truncate text-xs ${claim.open ? 'font-semibold text-amber-700' : 'text-slate-500'}`}>{claim.text}</span> : null}
      </div>
      <div className="col-span-2 flex flex-wrap items-center justify-start gap-1.5 md:col-span-1 md:justify-end">{actions}</div>
    </div>
  );
}

const TRIP_STATUS = { CONFIRMED: 'Confirmed', WAITLIST: 'Waitlisted', CANCELLED: 'Cancelled' };
const rupees = (v) => `₹${Number(v).toLocaleString('en-IN', { maximumFractionDigits: 2 })}`;
// "PREMIUM_ECONOMY" → "Premium economy"; train codes like "3A", "SL", "CC" stay as they are.
const classLabel = (v) => {
  const s = String(v || '').trim();
  return /^[A-Z_]{4,}$/.test(s) ? cap(s.toLowerCase().replace(/_/g, ' ')) : s || null;
};

/** The banner on an opened trip, worded like an opened booked request's (requestBanner). */
function tripBanner(trip, claim) {
  const refunded = Number(trip.refunded_amount || 0);
  if (trip.status === 'CANCELLED') {
    return { tone: 'slate', title: 'Cancelled', text: `This booking was cancelled${refunded ? `. ${rupees(refunded)} refunded` : ''}.` };
  }
  if (trip.status === 'WAITLIST') return { tone: 'amber', title: 'Waitlisted', text: 'The travel desk will confirm the ticket once the waitlist clears.' };
  if (claim.claimed) return { tone: 'ok', title: 'Booked. On a claim', text: 'This trip is already on one of your claims.' };
  if (claim.upcoming) return { tone: 'ok', title: 'Booked', text: 'Your ticket is ready. Claim it after you travel.' };
  if (claim.archived) return { tone: 'slate', title: 'Booked. Archived: too late to claim', text: claim.text };
  if (claim.late) return { tone: 'amber', title: 'Booked. Claim it now (late)', text: claim.text };
  return { tone: 'ok', title: 'Booked. Now claim it', text: claim.text || 'You can claim this trip now.' };
}

/**
 * The opened trip (My trips), laid out like an opened booked request: banner, then the trip leg
 * with its ticket and facts (left) and the ticket's details (right). `details`: undefined while
 * loading, false if it couldn't be loaded, null when the trip has no uploaded ticket.
 */
export function TripDetail({ trip, claim, details, onViewTicket, footer }) {
  const banner = tripBanner(trip, claim);
  const BannerIcon = banner.tone === 'ok' ? Check : banner.tone === 'rose' ? X : AlertTriangle;
  const t = details || {};
  const Icon = MODE_ICON[trip.mode] || FileText;
  const d = dayOf(trip.travel_date);
  const back = trip.return_date && trip.return_date !== trip.travel_date ? dayOf(trip.return_date) : null;
  const travelClass = classLabel(t.ticket_travel_class || trip.travel_class);
  const amount = t.ticket_amount ?? trip.amount;
  const pnr = t.pnr_or_booking_ref || trip.reference_id;
  const facts = [
    ['Purpose', cap(trip.purpose)],
    ['Travel type', trip.travel_type ? `${trip.travel_type === 'PROJECT' ? 'Project' : 'Non-project'}${trip.project_code ? ` · ${trip.project_code}` : ''}` : null],
    ['Booking status', TRIP_STATUS[trip.status] || trip.status],
  ].filter((f) => f[1]);
  const ticketRows = [
    ['PNR / booking ref', pnr, true],
    ['Class', travelClass],
    ['Ticket amount', amount != null ? rupees(amount) : null, true],
    ['Booked via', t.external_booking_source || trip.provider],
    ['Refunded', Number(trip.refunded_amount || 0) ? rupees(trip.refunded_amount) : null, true],
  ].filter((r) => r[1]);

  return (
    <div className="border-t border-slate-100 bg-[#fbfcfc] px-4 pb-4 pt-3.5 md:pl-[78px]">
      <div className={`mb-3 flex items-start gap-2.5 rounded-[11px] border px-3 py-2.5 text-[12.5px] ${BANNER[banner.tone]}`}>
        <BannerIcon size={16} className="mt-px flex-none" />
        <div>
          <b className="block text-[13px]">{banner.title}</b>
          {banner.text}
        </div>
      </div>
      <div className="grid gap-4 md:grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)]">
        <div className="min-w-0">
          <p className={EYEBROW}>Trip</p>
          <div className="mb-3.5 grid grid-cols-[26px_minmax(0,1fr)_auto] items-center gap-2.5 rounded-[10px] border border-slate-200 bg-white px-2.5 py-2">
            <span className="flex h-[26px] w-[26px] items-center justify-center rounded-lg bg-slate-100 text-slate-500">
              <Icon size={14} />
            </span>
            <div className="min-w-0">
              <b className="block truncate text-[12.5px] text-ink">
                {cap(trip.from_city)} → {cap(trip.to_city)}
              </b>
              <span className="text-[11.5px] text-slate-500">
                {MODE_NAME[trip.mode] || trip.mode}
                {d ? ` · ${weekdayDate(d)}` : ''}
                {back ? ` · back ${shortDate(back)}` : ''}
              </span>
              {travelClass || amount != null ? (
                <span className="mt-0.5 block text-[11.5px] text-slate-600">
                  Booked: <b className="text-ink">{[travelClass, amount != null ? rupees(amount) : null].filter(Boolean).join(' · ')}</b>
                </span>
              ) : null}
            </div>
            {trip.desk_ticket_id ? (
              <button
                type="button"
                onClick={onViewTicket}
                className="inline-flex h-7 max-w-[190px] items-center gap-1 rounded-lg border border-emerald-200 bg-white px-2.5 text-[11.5px] font-bold text-emerald-700 hover:bg-emerald-50"
              >
                <Check size={12} className="flex-none" />
                <span className="truncate">Ticket{pnr ? ` · PNR ${pnr}` : ''}</span>
              </button>
            ) : null}
          </div>

          {facts.length ? (
            <div className="mb-3.5 grid grid-cols-2 gap-2 sm:grid-cols-3">
              {facts.map(([k, v]) => (
                <div key={k} className="min-w-0 rounded-[10px] border border-slate-200 bg-white px-2.5 py-[7px]">
                  <div className="text-[10.5px] font-semibold text-slate-500">{k}</div>
                  <div className="break-words text-[12.5px] font-extrabold text-ink">{v}</div>
                </div>
              ))}
            </div>
          ) : null}

          {t.notes_for_employee ? <Quote label="Note from the travel desk" text={t.notes_for_employee} /> : null}
        </div>

        <div className="min-w-0">
          <p className={EYEBROW}>Ticket</p>
          <div className="overflow-hidden rounded-[10px] border border-slate-200 bg-white">
            {ticketRows.map(([k, v, mono]) => (
              <div key={k} className="flex items-baseline justify-between gap-3 border-t border-slate-100 px-3 py-2 first:border-t-0">
                <span className="text-[11.5px] font-semibold text-slate-500">{k}</span>
                <span className={`min-w-0 break-words text-right text-[12.5px] text-ink ${mono ? 'font-mono font-semibold' : 'font-extrabold'}`}>{v}</span>
              </div>
            ))}
          </div>
          <p className="mt-2 text-[11.5px] leading-relaxed text-slate-500">
            {!trip.desk_ticket_id ? (
              'No ticket file was uploaded for this trip.'
            ) : details === undefined ? (
              'Loading the ticket’s details…'
            ) : details === false ? (
              'The ticket’s details couldn’t be loaded. Use Ticket to open the file.'
            ) : (
              <>
                Uploaded as <b className="break-all text-slate-700">{details.original_filename}</b>
                {details.uploaded_by_name ? ` by ${details.uploaded_by_name}` : ''}
                {details.uploaded_at ? ` · ${formatDatetime(details.uploaded_at)}` : ''}
              </>
            )}
          </p>
        </div>
      </div>
      {footer ? <div className="mt-1 flex flex-wrap justify-end gap-2">{footer}</div> : null}
    </div>
  );
}
