import { ChevronDown, ChevronRight, Search } from 'lucide-react';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';

import OverridePanel, { RequestDetails, waitingFor } from '../../components/admin/OverridePanel';
import TravelRequestDelete from '../../components/admin/TravelRequestDelete';
import TravelRequestEdit from '../../components/admin/TravelRequestEdit';
import TripIssuePanel from '../../components/admin/TripIssuePanel';
import TripChangeHistory from '../../components/travel/TripChangeHistory';
import { PageHead, Pill, Tabs } from '../../components/approvals/ApprovalQueueParts';
import { Empty, day, errorText, money, rupees } from '../../components/finance/FinanceParts';
import { CARD } from '../../components/policy/PolicyAdminParts';
import { CLAIM_STAGE, TRAVEL_STATUS } from '../../components/reports/statusPalette';
import DateInput from '../../components/ui/DateInput';
import Pagination from '../../components/ui/Pagination';
import Skeleton from '../../components/ui/Skeleton';
import { useSetPageTitle } from '../../context/PageTitleContext';
import { usePagination } from '../../hooks/usePagination';
import useToast from '../../hooks/useToast';
import { adminApi } from '../../services/adminApi';
import { hasPermission } from '../../services/permissions';
import { reimbursementApi } from '../../services/reimbursementApi';
import { useAuthStore } from '../../store/authStore';
import { formatDate, formatRole } from '../../utils/formatters';

/*
 * All Requests: every claim (travel, general, relocation), travel request and relocation request,
 * past and in progress — what IT Admin used to split between All Claims and Stuck items. Anything
 * waiting on an approver says who and for how long; the Waiting / Past SLA tabs are the old Stuck
 * items list. A claim opens its own page (override and delete are there); a trip or a move opens
 * here, with the override when it's waiting on someone.
 *
 * Who sees what follows their permissions: claims for anyone allowed here; travel and relocation
 * requests, and what's waiting, for whoever can override approvals (IT Admin by default); travel
 * requests for whoever can delete them (an opened trip has "Delete travel request") or edit them
 * (edit_requests: an opened trip has "Edit travel request" until it's booked; a claim is edited on
 * its own page until it's paid). Finance and Payroll keep their view-only claims list ("All Claims").
 */

const RELOCATION_STATUS = {
  PENDING: ['Awaiting approval', '#f59e0b'],
  APPROVED: ['Approved', '#0F6B52'],
  REJECTED: ['Rejected', '#dc2626'],
  CANCELLED: ['Cancelled', '#94a3b8'],
};
// A change to a trip: waiting like a request, then approved (the trip changed) or not.
const CHANGE_STATUS = {
  PENDING: ['Awaiting approval', '#f59e0b'],
  PENDING_EXCEPTION: ['Exception review', '#a855f7'],
  APPROVED: ['Approved', '#0F6B52'],
  REJECTED: ['Rejected', '#dc2626'],
  WITHDRAWN: ['Withdrawn', '#94a3b8'],
  CANCELLED: ['Cancelled', '#94a3b8'],
};
const STATUS = { claim: CLAIM_STAGE, travel: TRAVEL_STATUS, relocation: RELOCATION_STATUS, travel_change: CHANGE_STATUS };
// Status tabs in this order (by label, so "Rejected" is one tab for every kind); anything else after.
const STATUS_ORDER = [
  ['travel', 'PENDING'],
  ['claim', 'PENDING_EXCEPTION'],
  ['claim', 'IN_APPROVAL'],
  ['claim', 'ON_HOLD'],
  ['travel', 'APPROVED'],
  ['travel', 'PARTIALLY_BOOKED'],
  ['travel', 'BOOKED'],
  ['claim', 'READY_FOR_PAYMENT'],
  ['claim', 'PAID'],
  ['claim', 'SENT_BACK'],
  ['claim', 'REJECTED'],
  ['travel', 'CANCELLED'],
];
const TYPES = {
  'claim:TRAVEL': ['Travel claim', 'sky'],
  'claim:GENERAL': ['General claim', 'violet'],
  'claim:RELOCATION': ['Relocation claim', 'orange'],
  travel: ['Travel request', 'brand'],
  travel_change: ['Trip change', 'violet'],
  relocation: ['Relocation request', 'amber'],
};
const INPUT = 'h-8 rounded-[10px] border border-slate-200 bg-white px-2.5 text-[12.5px] text-ink outline-none focus:border-brand';
const COLS = 'lg:grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)_150px_150px]';
const shortDay = (v) => (v ? formatDate(v) : '');

const statusOf = (row) => STATUS[row.kind]?.[row.status] || [String(row.status || '').replace(/_/g, ' '), '#94a3b8'];
const labelOf = (row) => statusOf(row)[0];

function StatusPill({ row }) {
  const [label, color] = statusOf(row);
  return (
    <span className="inline-flex items-center gap-1.5 whitespace-nowrap rounded-full px-2 py-0.5 text-[11px] font-bold" style={{ backgroundColor: `${color}1a`, color }}>
      <i className="h-1.5 w-1.5 rounded-full" style={{ backgroundColor: color }} />
      {label}
    </span>
  );
}

/** An opened trip's changes, if it has any (nothing shows when it has none). */
function TripChangesBox({ requestId, refreshKey }) {
  return (
    <div className="mt-3 empty:hidden">
      <TripChangeHistory requestId={requestId} viewer="admin" refreshKey={refreshKey} quiet />
    </div>
  );
}

function claimRow(c) {
  const category = c.reimbursement_category || 'TRAVEL';
  const trip = c.destination_city
    ? `${c.office_location || c.from_city || '—'} → ${c.destination_city}${c.departure_date ? ` · ${shortDay(c.departure_date)}–${day(c.return_date || c.departure_date)}` : ''}`
    : `${TYPES[`claim:${category}`]?.[0] || 'Claim'}`;
  return {
    key: `claim-${c.id}`,
    kind: 'claim',
    id: c.id,
    type: `claim:${category}`,
    reference: c.claim_reference || `CLM-${c.id}`,
    employee: c.employee_name,
    employeeId: c.employee_id,
    summary: trip,
    amount: c.compliance_report?.total_claimed,
    paid: c.status === 'PAID' ? c.payment_amount : null,
    status: c.status,
    submittedAt: c.submitted_at,
  };
}

function requestRow(r) {
  return {
    key: `${r.kind}-${r.item_id}`,
    kind: r.kind,
    id: r.item_id,
    type: r.kind,
    reference: r.reference,
    employee: r.employee_name,
    employeeId: r.employee_id,
    employeeUserId: r.employee_user_id,
    // Trips: why IT admin can't edit it (null when they can) — see TravelRequestEdit.
    adminEditBlocked: r.admin_edit_blocked ?? null,
    // Trips: the newest issue its traveller reported (trip_issue_service) — see TripIssuePanel.
    issue: r.issue ?? null,
    summary: r.summary,
    amount: r.amount,
    paid: null,
    status: r.status,
    submittedAt: r.submitted_at,
  };
}

export default function AllRequestsPage() {
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const permissions = useAuthStore((s) => s.profile?.permissions);
  // Trips, moves and what's waiting on an approver: whoever can override approvals (IT Admin).
  const canOverride = hasPermission(permissions, 'override_approvals');
  const canDelete = hasPermission(permissions, 'delete_claims');
  const canDeleteTrips = hasPermission(permissions, 'delete_travel_requests');
  const canEdit = hasPermission(permissions, 'edit_requests');
  // Travel requests: whoever can override approvals, or delete or edit them (only trips, then).
  const seesTrips = canOverride || canDeleteTrips || canEdit;
  // Claims: the same permissions the server's all-claims list takes.
  const seesClaims = ['view_reports', 'process_payments', 'delete_claims', 'override_approvals', 'edit_requests'].some((p) => hasPermission(permissions, p));
  const { showToast } = useToast();
  useSetPageTitle(seesTrips ? 'All Requests' : 'All Claims');

  const [claims, setClaims] = useState([]);
  const [requests, setRequests] = useState([]);
  // `${kind}-${id}` → where it's waiting (the override service's row), for what's waiting now.
  const [waiting, setWaiting] = useState({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  // /admin/stuck-items (the old Stuck items page) lands on the Waiting tab; an issue
  // notification (?show=issues) on Reported issues.
  const [tab, setTab] = useState(() => {
    if (canOverride && params.get('show') === 'waiting') return 'waiting';
    if (canEdit && params.get('show') === 'issues') return 'issues';
    return 'all';
  });
  const [type, setType] = useState('');
  const [query, setQuery] = useState('');
  const [from, setFrom] = useState('');
  const [to, setTo] = useState('');
  const [openKey, setOpenKey] = useState(null);
  // Where an opened trip / move was waiting when it was opened: its override stays in view (with
  // its outcome) after acting, until the row is closed.
  const [openItem, setOpenItem] = useState(null);
  // Bumped after an edit, so the opened trip's details are fetched again.
  const [editCount, setEditCount] = useState(0);

  const loadRequests = useCallback(async () => {
    if (!seesTrips) return;
    const [list, stuck] = await Promise.all([adminApi.allRequests(), canOverride ? adminApi.overrideItems() : Promise.resolve({ data: [] })]);
    setRequests(list.data || []);
    setWaiting(Object.fromEntries((stuck.data || []).map((w) => [`${w.kind}-${w.item_id}`, w])));
  }, [canOverride, seesTrips]);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [claimRes] = await Promise.all([seesClaims ? reimbursementApi.claims({ all_claims: true }) : Promise.resolve({ data: [] }), loadRequests()]);
      setClaims(claimRes.data || []);
    } catch (e) {
      setError(errorText(e, e.message || 'Failed to load'));
    } finally {
      setLoading(false);
    }
  }, [loadRequests, seesClaims]);
  useEffect(() => {
    load();
  }, [load]);

  const rows = useMemo(() => {
    const all = [...claims.map(claimRow), ...requests.map(requestRow)];
    return all.sort((a, b) => String(b.submittedAt || '').localeCompare(String(a.submittedAt || '')));
  }, [claims, requests]);

  // Type, search and dates narrow the list first; the tabs then count within that.
  const narrowed = useMemo(() => {
    const q = query.trim().toLowerCase();
    return rows.filter((r) => {
      if (type && r.type !== type) return false;
      const sub = r.submittedAt ? String(r.submittedAt).slice(0, 10) : '';
      if (from && sub && sub < from) return false;
      if (to && sub && sub > to) return false;
      if (!q) return true;
      return [r.reference, r.employee, r.employeeId, r.summary, waiting[r.key]?.step_label]
        .filter(Boolean)
        .some((v) => String(v).toLowerCase().includes(q));
    });
  }, [rows, type, query, from, to, waiting]);

  const statusTabs = useMemo(() => {
    const ordered = STATUS_ORDER.map(([kind, status]) => STATUS[kind][status][0]);
    const present = [...new Set(rows.map(labelOf))];
    return [...new Set([...ordered, ...present])].filter((label) => present.includes(label));
  }, [rows]);

  const isWaiting = (r) => Boolean(waiting[r.key]);
  const isOverdue = (r) => Boolean(waiting[r.key]?.overdue);
  // A reported issue still being dealt with: waiting for IT Admin (OPEN), or reopened for the
  // traveller's change (REOPENED).
  const hasLiveIssue = (r) => r.issue?.status === 'OPEN' || r.issue?.status === 'REOPENED';
  const issueWaits = (r) => r.issue?.status === 'OPEN';
  let shown;
  if (tab === 'issues') {
    // Waiting for IT Admin first, then the oldest.
    shown = narrowed
      .filter(hasLiveIssue)
      .sort((a, b) => (issueWaits(a) !== issueWaits(b) ? (issueWaits(a) ? -1 : 1) : String(a.issue.created_at).localeCompare(String(b.issue.created_at))));
  } else if (tab === 'waiting' || tab === 'overdue') {
    // Past SLA first, then the longest waiting — the old Stuck items order.
    shown = narrowed
      .filter(tab === 'waiting' ? isWaiting : isOverdue)
      .sort((a, b) => {
        const wa = waiting[a.key];
        const wb = waiting[b.key];
        if (wa.overdue !== wb.overdue) return wa.overdue ? -1 : 1;
        return String(wa.waiting_since || '9').localeCompare(String(wb.waiting_since || '9'));
      });
  } else {
    shown = tab === 'all' ? narrowed : narrowed.filter((r) => labelOf(r) === tab);
  }
  const { page, setPage, totalPages, pageItems, startIndex, pageSize, total } = usePagination(shown);

  const waitingCount = rows.filter(isWaiting).length;
  const overdueCount = rows.filter(isOverdue).length;
  const issueCount = rows.filter(issueWaits).length;
  const tabs = [
    { key: 'all', label: 'All', count: narrowed.length },
    ...(canEdit ? [{ key: 'issues', label: 'Reported issues', count: narrowed.filter(issueWaits).length }] : []),
    ...(canOverride
      ? [
          { key: 'waiting', label: 'Waiting on an approver', count: narrowed.filter(isWaiting).length },
          { key: 'overdue', label: 'Past SLA', count: narrowed.filter(isOverdue).length },
        ]
      : []),
    ...statusTabs.map((label) => ({ key: label, label, count: narrowed.filter((r) => labelOf(r) === label).length })),
  ];

  const claimed = claims.reduce((n, c) => n + Number(c.compliance_report?.total_claimed || 0), 0);
  const stats = canOverride
    ? [
        { label: 'Claims', value: claims.length },
        { label: 'Travel & relocation', value: requests.length },
        { label: 'Waiting on an approver', value: waitingCount },
        { label: 'Past SLA', value: overdueCount, tone: overdueCount ? 'rose' : undefined },
      ]
    : [
        { label: 'Claims', value: claims.length },
        { label: 'Claimed', value: rupees(claimed) },
        { label: 'Still open', value: claims.filter((c) => !['PAID', 'REJECTED'].includes(c.status)).length },
      ];
  if (canEdit) stats.push({ label: 'Issues reported', value: issueCount, tone: issueCount ? 'amber' : undefined });
  let sub = 'Every claim across the company, view only. Click one to open it.';
  if (canOverride) {
    sub =
      'Every claim, travel request and relocation request, past and in progress. Anything waiting on an approver can be moved along: open a claim to override or delete it, or open a trip or relocation to override it here.';
  } else if (canDeleteTrips || canEdit) {
    sub = `Every claim and travel request across the company, past and in progress. Open a claim to see it in full${canEdit ? ' or edit it' : ''}, or a trip to ${[canEdit && 'edit', canDeleteTrips && 'delete'].filter(Boolean).join(' or ')} it.`;
  } else if (canDelete) {
    sub = 'Every claim across the company, past and in approval. Open one to see it in full, or to delete it.';
  }
  if (canOverride && canEdit) sub += ' A trip opened here can be edited until 30 days after it ends, and a claim on its page until it is paid.';
  if (canOverride && canDeleteTrips) sub += ' A trip opened here can also be deleted for good.';
  if (canEdit) sub += ' Issues travellers report on their trips wait under Reported issues: reopen the trip for a change, or close the issue with a reply.';

  const toggle = (r) => {
    if (openKey === r.key) {
      setOpenKey(null);
      setOpenItem(null);
      return;
    }
    setOpenKey(r.key);
    setOpenItem(waiting[r.key] || null);
  };

  // After an override on a trip / move: update where it's waiting (or that it no longer is), and
  // load the list again for its new status. The open panel keeps showing the outcome.
  const onOverridden = (r, now) => {
    setWaiting((prev) => {
      const next = { ...prev };
      if (now) next[r.key] = now;
      else delete next[r.key];
      return next;
    });
    loadRequests().catch(() => {});
  };

  // A deleted trip leaves the list (and closes) at once; the list is then loaded again.
  const onTripDeleted = (r) => {
    setOpenKey(null);
    setOpenItem(null);
    setRequests((prev) => prev.filter((x) => !(x.kind === r.kind && x.item_id === r.id)));
    showToast(`${r.reference} was deleted. ${r.employee || 'The traveller'} has been told in Travora.`, 'success');
    loadRequests().catch(() => {});
  };

  const onTripEdited = () => {
    setEditCount((n) => n + 1);
    loadRequests().catch(() => {});
  };

  const onIssueDone = (r, how) => {
    showToast(
      how === 'reopen'
        ? `${r.reference} reopened. ${r.employee || 'The traveller'} can now request a change and has been told.`
        : `Issue closed. ${r.employee || 'The traveller'} has been sent your reply.`,
      'success',
    );
    loadRequests().catch(() => {});
  };

  const typeOptions = Object.entries(TYPES).filter(([key]) => canOverride || key.startsWith('claim:') || ((canDeleteTrips || canEdit) && key === 'travel'));

  return (
    <section className="flex flex-col gap-3.5">
      <PageHead title={seesTrips ? 'All requests' : 'All claims'} sub={sub} stats={stats} />
      {error ? (
        <div role="alert" className="rounded-[10px] border border-amber-200 bg-amber-50 px-3 py-2.5 text-[13px] text-amber-900">
          {error}
        </div>
      ) : null}
      <Tabs label="Show" tabs={tabs} value={tab} onChange={setTab} />
      <div role="group" aria-label="Filters" className="flex flex-wrap items-center gap-2 rounded-[14px] border border-slate-200 bg-white px-3 py-2.5">
        <select aria-label="Type" className="h-8 rounded-[10px] border border-slate-200 bg-white px-2.5 text-xs font-semibold text-slate-700" value={type} onChange={(e) => setType(e.target.value)}>
          <option value="">All types</option>
          {typeOptions.map(([key, [label]]) => (
            <option key={key} value={key}>
              {label}s
            </option>
          ))}
        </select>
        <label className="relative">
          <span className="sr-only">Search</span>
          <Search size={14} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-slate-400" />
          <input
            className={`${INPUT} w-[250px] pl-8`}
            placeholder={seesTrips ? 'Search reference, employee, route, step' : 'Search claim, employee or city'}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </label>
        <span className="text-xs text-slate-500">Submitted</span>
        <DateInput aria-label="Submitted from" className={INPUT} value={from} onChange={(e) => setFrom(e.target.value)} />
        <span className="text-xs text-slate-500">to</span>
        <DateInput aria-label="Submitted until" className={INPUT} value={to} min={from || undefined} onChange={(e) => setTo(e.target.value)} />
        {type || query || from || to ? (
          <button
            type="button"
            className="text-xs font-bold text-brand hover:underline"
            onClick={() => {
              setType('');
              setQuery('');
              setFrom('');
              setTo('');
            }}
          >
            Clear filters
          </button>
        ) : null}
      </div>

      <section aria-label={seesTrips ? 'Requests' : 'Claims'} className={CARD}>
        <div className={`hidden gap-3.5 bg-slate-50 px-4 py-[9px] text-[11px] font-bold text-slate-500 lg:grid ${COLS}`}>
          <span>{seesTrips ? 'Request' : 'Claim'}</span>
          <span>Trip / type</span>
          <span className="text-right">Amount</span>
          <span>Status</span>
        </div>
        {loading ? (
          <div className="p-4">
            <Skeleton variant="table" rows={5} columns={4} />
          </div>
        ) : shown.length ? (
          pageItems.map((r) => {
            const [typeLabel, typeTone] = TYPES[r.type] || TYPES['claim:TRAVEL'];
            const w = waiting[r.key];
            const opens = r.kind !== 'claim';
            const open = openKey === r.key;
            return (
              <div key={r.key} className="border-t border-slate-100 first:border-t-0">
                <button
                  type="button"
                  aria-expanded={opens ? open : undefined}
                  onClick={() => (opens ? toggle(r) : navigate(`/claims/${r.id}`))}
                  className={`grid w-full grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3.5 gap-y-1.5 px-4 py-3 text-left ${open ? 'bg-slate-50' : 'hover:bg-[#fbfdfc]'} ${COLS}`}
                >
                  <span className="min-w-0">
                    <b className="flex flex-wrap items-center gap-[7px] text-[13.5px] text-ink">
                      {r.reference} <Pill tone={typeTone}>{typeLabel}</Pill>
                      {w?.overdue ? <Pill tone="rose">Past SLA</Pill> : null}
                      {canEdit && r.issue?.status === 'OPEN' ? <Pill tone="amber">Issue reported</Pill> : null}
                      {canEdit && r.issue?.status === 'REOPENED' ? <Pill tone="sky">Reopened for a change</Pill> : null}
                    </b>
                    <span className="block text-xs text-slate-500">
                      {r.employee || 'Employee'}
                      {r.employeeId ? ` (${r.employeeId})` : ''} · {r.submittedAt ? `submitted ${day(r.submittedAt)}` : 'not submitted'}
                    </span>
                    {w ? (
                      <span className="block text-xs text-amber-800">
                        Waiting on <b className="font-semibold">{w.step_label}</b>
                        {w.step_role ? ` (${formatRole(w.step_role)})` : ''} for {waitingFor(w.waiting_since)}
                      </span>
                    ) : null}
                    <span className="block text-xs text-slate-500 lg:hidden">{r.summary}</span>
                  </span>
                  <span className="hidden text-xs text-slate-500 lg:block">{r.summary}</span>
                  <span className="text-right">
                    <b className="block font-mono text-[13px] font-semibold tabular-nums text-ink">{r.amount != null ? money(r.amount) : '—'}</b>
                    {r.paid != null ? <span className="text-xs text-slate-500">paid {money(r.paid)}</span> : null}
                  </span>
                  <span className="col-span-2 flex items-center justify-between gap-2 lg:col-span-1">
                    <StatusPill row={r} />
                    {opens ? (
                      <ChevronDown size={15} className={`shrink-0 text-slate-400 transition-transform ${open ? 'rotate-180' : ''}`} />
                    ) : (
                      <ChevronRight size={15} className="shrink-0 text-slate-300" />
                    )}
                  </span>
                </button>
                {open ? (
                  <div className="border-t border-slate-100 bg-slate-50/60 p-3">
                    <TripIssuePanel row={r} onDone={(how) => onIssueDone(r, how)} />
                    {openItem ? (
                      <OverridePanel key={`${r.key}-${editCount}`} item={openItem} onDone={(now) => onOverridden(r, now)} />
                    ) : (
                      <RequestDetails key={`${r.key}-${editCount}`} kind={r.kind} id={r.id} summary={r.summary} />
                    )}
                    {r.kind === 'travel' ? <TripChangesBox requestId={r.id} refreshKey={editCount} /> : null}
                    <TravelRequestEdit key={`edit-${r.key}`} row={r} onEdited={onTripEdited} />
                    <TravelRequestDelete key={`delete-${r.key}`} row={r} onDeleted={onTripDeleted} />
                  </div>
                ) : null}
              </div>
            );
          })
        ) : (
          <Empty title={rows.length ? 'Nothing here' : 'Nothing yet'}>
            {rows.length ? 'Try another tab or clear the filters.' : 'Submitted claims and requests show up here.'}
          </Empty>
        )}
        <Pagination page={page} totalPages={totalPages} onPageChange={setPage} total={total} pageSize={pageSize} startIndex={startIndex} />
      </section>
    </section>
  );
}
