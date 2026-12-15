import { useCallback, useEffect, useMemo, useState } from 'react';
import { AlertTriangle, Check, Clock, Eye, Search } from 'lucide-react';
import { Link, useSearchParams } from 'react-router-dom';

import ApprovalReviewModal from '../components/approvals/ApprovalReviewModal';
import { itemName } from '../components/approvals/ExceptionApprovalPanel';
import { DecidedPill, PageHead, ago, inr, shortDay, shortType, slaLeft, travelShape } from '../components/approvals/ApprovalQueueParts';
import { relocationRef } from '../components/claims/ClaimRelocationSteps';
import { dayOf, daysBetween, today } from '../components/home/HomeParts';
import { changeFirstDay } from '../components/travel/TravelChangeApprovalPanel';
import { travelRef } from '../components/travel/travelRequestView';
import { useSetPageTitle } from '../context/PageTitleContext';
import { hasAnyPermission } from '../services/permissions';
import { reimbursementApi } from '../services/reimbursementApi';
import { useAuthStore } from '../store/authStore';

/*
 * Pending Approvals: one inbox for everything waiting on this approver (since 15/12/2026) —
 * claims, travel requests, changes to trips, relocation requests and policy exceptions — in one
 * table, most urgent first. Anything outside policy is shaded amber; an exception sits on the claim
 * or trip it belongs to rather than in a list of its own. Review opens the same window for every
 * kind (components/approvals/ApprovalReviewModal).
 */

// Same gate as the claims/pending-approvals endpoint — a Recruiter reaches this page for
// relocation only and holds none of these.
const CLAIM_QUEUE_PERMISSIONS = ['approve_claims', 'process_payments', 'approve_exception'];
// Same gate as the exception list (reports/exception-requests) and Exception history.
const EXCEPTION_PERMISSIONS = ['approve_claims', 'configure_policy', 'approve_exception'];

const CATEGORY = { TRAVEL: 'Travel claim', GENERAL: 'General claim', RELOCATION: 'Relocation claim' };

const FILTERS = [
  ['all', 'All'],
  ['exceptions', 'With exceptions'],
  ['claims', 'Claims'],
  ['travel', 'Travel requests'],
  ['changes', 'Trip changes'],
  ['relocation', 'Relocation'],
  ['overdue', 'SLA passed'],
];
const KIND_OF_FILTER = { claims: 'claim', travel: 'travel', changes: 'change', relocation: 'relocation' };

const routeText = (stops) => stops.filter(Boolean).join(' → ');

/** "Delhi → Mumbai · 2026-10-02–2026-10-18" (the claim queue's trip_summary) → route + dates. */
function tripParts(summary) {
  if (!summary || summary === '—') return { route: null, dates: null };
  const [route, span] = summary.split(' · ');
  const [from, to] = (span || '').split('–');
  return { route, dates: from ? `${shortDay(from)}${to ? ` – ${shortDay(to)}` : ''}` : null };
}

/** When the item is due: its SLA, else (trips) how soon they travel. */
function waiting(deadline, travelDay, now) {
  const left = slaLeft(deadline, now);
  if (left) {
    return { text: left.over ? `Past SLA by ${left.text}` : `${left.text} left`, tone: left.over ? 'rose' : left.hours < 12 ? 'amber' : 'slate', overdue: left.over };
  }
  if (travelDay) {
    const days = daysBetween(today(), travelDay);
    if (days < 0) return { text: `Travel date passed ${days === -1 ? 'yesterday' : `${-days} days ago`}`, tone: 'amber', overdue: false };
    if (days === 0) return { text: 'Travels today', tone: 'amber', overdue: false };
    return { text: `Travels in ${days} day${days === 1 ? '' : 's'}`, tone: days <= 3 ? 'amber' : 'slate', overdue: false };
  }
  return { text: 'No SLA', tone: 'slate', overdue: false };
}

/** An exception row (reports/exception-requests) as an inbox item, on the claim or trip it belongs to. */
function exceptionItem(row) {
  const step = (row.decisions || []).find((d) => d.status === 'PENDING');
  const types = row.exception_types?.length ? row.exception_types : [row.exception_type];
  const flags = row.itemized && row.items?.length ? row.items.map(itemName) : types.map(shortType);
  const base = {
    key: `exc-${row.exception_id}`,
    exception: row,
    name: row.employee,
    card: row.employee_card,
    level: row.employee_card?.impact_level_code,
    flags,
    hasException: true,
    deadline: step?.sla_deadline_at,
    asked: row.requested_on,
  };
  const tr = row.travel_request;
  if (row.claim_id && !tr) {
    return {
      ...base,
      kind: 'claim',
      claimId: row.claim_id,
      ref: row.claim_ref,
      typeLabel: 'Claim',
      whatFor: row.itemized ? `${(row.items || []).length} exception${(row.items || []).length === 1 ? '' : 's'} to decide` : row.expense_category_name || 'Claim expense',
      amount: row.claimed_amount,
    };
  }
  if (tr) {
    const shape = travelShape(tr);
    const day = dayOf(shape.first);
    return {
      ...base,
      kind: row.travel_change ? 'change' : 'travel',
      ref: row.travel_change ? row.travel_change.reference : travelRef(tr.id, tr.reference),
      typeLabel: row.travel_change ? 'Trip change' : 'Travel request',
      whatFor: routeText(shape.stops) || 'Trip',
      whatSub: [shape.first ? shortDay(shape.first) : null, tr.purpose].filter(Boolean).join(' · '),
      travelDay: day,
    };
  }
  return { ...base, kind: 'exception', ref: row.exception_ref, typeLabel: 'Policy exception', whatFor: row.description || types.map(shortType).join(', ') };
}

export default function PendingApprovals() {
  useSetPageTitle('Pending Approvals');
  const profile = useAuthStore((state) => state.profile);
  const permissions = profile?.permissions;
  const scope = profile?.approver_scope;
  const [searchParams, setSearchParams] = useSearchParams();

  // Which lists this person decides on: claims by permission; travel requests, relocations and
  // exceptions by the live Approval Matrix (profile.approver_scope), as the server checks too.
  const sees = useMemo(
    () => ({
      claims: hasAnyPermission(permissions, CLAIM_QUEUE_PERMISSIONS) && (scope?.claim_approvals ?? true),
      travel: Boolean(scope?.travel_request || profile?.is_acting_delegate),
      relocation: Boolean(scope?.relocation),
      exceptions: hasAnyPermission(permissions, EXCEPTION_PERMISSIONS) && Boolean(scope?.exceptions?.length || profile?.is_acting_delegate),
    }),
    [permissions, scope?.claim_approvals, scope?.travel_request, scope?.relocation, scope?.exceptions?.length, profile?.is_acting_delegate],
  );

  const [lists, setLists] = useState({ claims: [], travel: [], changes: [], relocation: [], exceptions: [] });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [now, setNow] = useState(Date.now());
  const [decided, setDecided] = useState({});
  const [query, setQuery] = useState('');
  const [open, setOpen] = useState(null);

  const tabParam = searchParams.get('tab');
  const filter = FILTERS.some(([key]) => key === tabParam) ? tabParam : 'all';
  const setFilter = (key) => setSearchParams(key === 'all' ? {} : { tab: key });

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    const empty = { data: [] };
    try {
      const [claims, travel, changes, relocation, exceptions] = await Promise.all([
        sees.claims ? reimbursementApi.pendingApprovals() : empty,
        sees.travel ? reimbursementApi.travelRequestsManagerPending() : empty,
        sees.travel ? reimbursementApi.travelChangesPending().catch(() => empty) : empty,
        sees.relocation ? reimbursementApi.relocationPending() : empty,
        // status=PENDING returns only the exceptions whose current step this person decides.
        sees.exceptions ? reimbursementApi.exceptionRequestsLog({ status: 'PENDING' }).catch(() => empty) : empty,
      ]);
      setLists({
        // Claims at the Finance step are paid from the Payment Queue, not decided here.
        claims: (claims.data || []).filter((row) => !row.is_payment),
        travel: travel.data || [],
        changes: changes.data || [],
        relocation: relocation.data || [],
        exceptions: exceptions.data || [],
      });
      setDecided({});
    } catch (e) {
      setError(e?.response?.data?.detail || e.message || 'Failed to load what is waiting');
    } finally {
      setLoading(false);
    }
  }, [sees]);

  useEffect(() => {
    load();
  }, [load]);

  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 60000);
    return () => clearInterval(timer);
  }, []);

  const items = useMemo(() => {
    const out = [];
    for (const r of lists.claims) {
      const { route, dates } = tripParts(r.trip_summary);
      const flags = (r.exceptions_summary || []).filter((x) => x !== 'Compliant');
      out.push({
        key: `claim-${r.claim_id}`,
        kind: 'claim',
        claimId: r.claim_id,
        claimCategory: r.reimbursement_category,
        ref: r.claim_reference,
        typeLabel: CATEGORY[r.reimbursement_category] || 'Claim',
        name: r.employee_name,
        card: r.employee_card,
        level: r.employee_card?.impact_level_code,
        department: r.department,
        whatFor: route || (r.reimbursement_category === 'GENERAL' ? 'General reimbursement' : 'Claim'),
        whatSub: dates,
        flags,
        hasException: flags.length > 0,
        amount: r.amount,
        deadline: r.sla_deadline_at,
        passedOver: r.sla_passed_over,
        asked: r.submitted_at,
      });
    }
    for (const t of lists.travel) {
      const req = t.request;
      const shape = travelShape(req);
      out.push({
        key: `travel-${req.id}`,
        kind: 'travel',
        travel: t,
        ref: travelRef(req.id, req.reference),
        typeLabel: 'Travel request',
        name: t.employee_display_name,
        card: t.employee_card,
        level: t.employee_card?.impact_level_code || t.impact_level_code,
        whatFor: routeText(shape.stops),
        whatSub: [shape.kind, shape.first ? shortDay(shape.first) : null, req.purpose].filter(Boolean).join(' · '),
        flags: req.exception ? [shortType(req.exception.exception_type)] : [],
        hasException: Boolean(req.exception),
        travelDay: dayOf(shape.first),
        passedOver: t.sla_passed_over,
        asked: req.requested_at,
      });
    }
    for (const c of lists.changes) {
      const stage = (c.stages || []).find((s) => s.status === 'PENDING');
      out.push({
        key: `change-${c.id}`,
        kind: 'change',
        change: c,
        ref: c.reference,
        typeLabel: 'Trip change',
        name: c.employee_name,
        card: c.employee_card,
        level: c.employee_card?.impact_level_code || c.impact_level_code,
        whatFor: (c.summary || [])[0] || `Change to ${c.trip_reference}`,
        whatSub: [(c.summary || []).length > 1 ? `+${c.summary.length - 1} more` : null, c.trip_reference].filter(Boolean).join(' · '),
        flags: c.exception ? ['Policy exception'] : [],
        hasException: Boolean(c.exception),
        deadline: stage?.sla_deadline_at,
        travelDay: dayOf(changeFirstDay(c)),
        passedOver: c.sla_passed_over,
        asked: c.created_at,
      });
    }
    for (const row of lists.relocation) {
      const stage = (row.stages || []).find((s) => s.stage_number === row.current_approval_stage);
      out.push({
        key: `relocation-${row.id}`,
        kind: 'relocation',
        relocation: row,
        ref: relocationRef(row),
        typeLabel: 'Relocation',
        name: row.employee_name,
        card: row.employee_card,
        level: row.employee_card?.impact_level_code,
        whatFor: routeText([row.origin_city, row.destination_city]),
        whatSub: row.details?.travel_date ? `Moving ${shortDay(row.details.travel_date)}` : null,
        flags: [],
        hasException: false,
        amount: row.estimated_amount,
        amountNote: 'Estimate',
        deadline: stage?.sla_deadline_at,
        passedOver: row.sla_passed_over,
        asked: row.created_at,
      });
    }
    for (const row of lists.exceptions) out.push(exceptionItem(row));

    return out
      .map((item) => {
        const w = waiting(item.deadline, item.travelDay, now);
        const at = item.deadline ? new Date(item.deadline).getTime() : item.travelDay ? item.travelDay.getTime() : Number.MAX_SAFE_INTEGER;
        return { ...item, waitingText: w.text, waitingTone: w.tone, overdue: w.overdue, sortAt: at, decided: decided[item.key] || null };
      })
      .sort((a, b) => Number(b.overdue) - Number(a.overdue) || a.sortAt - b.sortAt);
  }, [lists, now, decided]);

  const live = items.filter((i) => !i.decided);
  const counts = {
    all: live.length,
    exceptions: live.filter((i) => i.hasException).length,
    claims: live.filter((i) => i.kind === 'claim').length,
    travel: live.filter((i) => i.kind === 'travel').length,
    changes: live.filter((i) => i.kind === 'change').length,
    relocation: live.filter((i) => i.kind === 'relocation').length,
    overdue: live.filter((i) => i.overdue).length,
  };
  const chips = FILTERS.filter(([key]) => {
    if (key === 'claims') return sees.claims || sees.exceptions;
    if (key === 'travel' || key === 'changes') return sees.travel || sees.exceptions;
    if (key === 'relocation') return sees.relocation;
    return true;
  });

  const q = query.trim().toLowerCase();
  const shown = items.filter((i) => {
    if (filter === 'exceptions' && !i.hasException) return false;
    if (filter === 'overdue' && !i.overdue) return false;
    if (KIND_OF_FILTER[filter] && i.kind !== KIND_OF_FILTER[filter]) return false;
    if (!q) return true;
    return [i.ref, i.name, i.whatFor, i.whatSub, i.card?.department, i.level].some((v) => String(v || '').toLowerCase().includes(q));
  });

  const openItem = open ? items.find((i) => i.key === open) : null;

  return (
    <section className="flex flex-col gap-3.5">
      <PageHead
        title="Pending approvals"
        sub="Everything waiting for your decision in one place: claims, trips, trip changes, relocation and policy exceptions. Most urgent first."
        stats={[
          { label: 'Waiting on you', value: counts.all },
          { label: 'With exceptions', value: counts.exceptions, tone: 'amber' },
          { label: 'Past SLA', value: counts.overdue, tone: 'rose' },
        ]}
      />

      <div className="flex flex-wrap items-center justify-between gap-2.5">
        <div role="group" aria-label="Show" className="flex flex-wrap gap-1.5">
          {chips.map(([key, label]) => {
            const on = filter === key;
            const warn = key === 'exceptions' || key === 'overdue';
            return (
              <button
                key={key}
                type="button"
                aria-pressed={on}
                onClick={() => setFilter(key)}
                className={`inline-flex h-8 items-center gap-1.5 rounded-full border px-3 text-xs font-bold transition-colors ${
                  on ? 'border-ink bg-ink text-white' : 'border-slate-200 bg-white text-slate-600 hover:bg-slate-50'
                }`}
              >
                {key === 'exceptions' ? <AlertTriangle size={12} className={on ? '' : 'text-amber-600'} /> : null}
                {label}
                <span
                  className={`rounded-full px-1.5 text-[10.5px] ${
                    on ? 'bg-white/20 text-white' : warn && counts[key] ? (key === 'overdue' ? 'bg-rose-50 text-rose-700' : 'bg-amber-100 text-amber-800') : 'bg-slate-100 text-slate-500'
                  }`}
                >
                  {counts[key]}
                </span>
              </button>
            );
          })}
        </div>
        <div className="flex flex-wrap items-center gap-2.5">
          {hasAnyPermission(permissions, EXCEPTION_PERMISSIONS) && sees.exceptions ? (
            <Link to="/hr/exceptions" className="text-xs font-bold text-brand hover:underline">
              Exception history
            </Link>
          ) : null}
          <label className="inline-flex h-9 w-[260px] items-center gap-2 rounded-[10px] border border-slate-200 bg-white px-3 text-slate-400 focus-within:border-brand">
            <Search size={14} />
            <input
              type="search"
              aria-label="Search approvals"
              placeholder="Search name, CLM-, TR-, city"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              className="w-full bg-transparent text-[13px] text-ink outline-none placeholder:text-slate-400"
            />
          </label>
        </div>
      </div>

      {error ? <div className="rounded-xl border border-amber-200 bg-amber-50 p-3.5 text-[13px] text-amber-900">{error}</div> : null}

      <div className="overflow-x-auto rounded-[14px] border border-slate-200 bg-white">
        <table className="w-full min-w-[980px] border-separate border-spacing-0 text-[13px]">
          <thead>
            <tr className="text-left text-[10.5px] font-bold uppercase tracking-[0.06em] text-slate-500">
              <th scope="col" className="w-[13%] border-b border-slate-200 bg-slate-50 py-2.5 pl-4 pr-3">Type</th>
              <th scope="col" className="w-[19%] border-b border-slate-200 bg-slate-50 py-2.5 pr-3">Employee</th>
              <th scope="col" className="w-[22%] border-b border-slate-200 bg-slate-50 py-2.5 pr-3">What for</th>
              <th scope="col" className="w-[17%] border-b border-slate-200 bg-slate-50 py-2.5 pr-3">Policy</th>
              <th scope="col" className="w-[10%] border-b border-slate-200 bg-slate-50 py-2.5 pr-3 text-right">Amount</th>
              <th scope="col" className="w-[11%] border-b border-slate-200 bg-slate-50 py-2.5 pr-3">Waiting</th>
              <th scope="col" className="w-[8%] border-b border-slate-200 bg-slate-50 py-2.5 pr-4 text-right">
                <span className="sr-only">Review</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {loading && !items.length ? (
              <tr>
                <td colSpan={7} className="px-4 py-6 text-xs font-bold text-slate-500">
                  <span className="inline-flex items-center gap-2">
                    <Clock className="animate-spin text-slate-400" size={15} /> Loading what&apos;s waiting…
                  </span>
                </td>
              </tr>
            ) : null}
            {!loading && !shown.length ? (
              <tr>
                <td colSpan={7} className="px-4 py-10 text-center text-[12.5px] text-slate-500">
                  <b className="mb-0.5 block text-sm text-ink">{items.length ? 'Nothing matches' : 'Nothing waiting on you'}</b>
                  {items.length ? 'Try another filter or clear the search.' : "You're all caught up. New requests show up here."}
                </td>
              </tr>
            ) : null}
            {shown.map((i) => {
              const cell = `border-b border-slate-100 py-3 pr-3 align-top ${i.hasException && !i.decided ? 'bg-amber-50/60' : ''}`;
              return (
                <tr key={i.key} className={`group ${i.decided ? 'opacity-70' : ''}`}>
                  <td className={`${cell} relative pl-4`}>
                    {i.hasException && !i.decided ? <span aria-hidden="true" className="absolute inset-y-0 left-0 w-1 bg-amber-500" /> : null}
                    <div className="font-bold text-ink">{i.typeLabel}</div>
                    <div className="mt-0.5 font-mono text-[11.5px] text-slate-500">{i.ref}</div>
                  </td>
                  <td className={cell}>
                    <div className="flex flex-wrap items-center gap-1.5 font-bold text-ink">
                      {i.name || '—'}
                      {i.level ? <span className="rounded-md bg-brand/10 px-1.5 py-px text-[11px] font-extrabold text-brand">{i.level}</span> : null}
                    </div>
                    <div className="mt-0.5 truncate text-[11.5px] text-slate-500">
                      {[i.card?.designation, i.card?.department || i.department].filter(Boolean).join(' · ') || ' '}
                    </div>
                  </td>
                  <td className={cell}>
                    <div className="font-semibold text-ink">{i.whatFor}</div>
                    {i.whatSub ? <div className="mt-0.5 text-[11.5px] text-slate-500">{i.whatSub}</div> : null}
                  </td>
                  <td className={cell}>
                    {i.flags.length ? (
                      <div className="flex flex-wrap gap-1">
                        {i.flags.slice(0, 3).map((f) => (
                          <span key={f} className="inline-flex items-center gap-1 rounded-full bg-amber-100 px-2 py-0.5 text-[11px] font-bold text-amber-800">
                            <AlertTriangle size={10} /> {f}
                          </span>
                        ))}
                        {i.flags.length > 3 ? <span className="rounded-full bg-amber-100 px-2 py-0.5 text-[11px] font-bold text-amber-800">+{i.flags.length - 3}</span> : null}
                      </div>
                    ) : (
                      <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2 py-0.5 text-[11px] font-bold text-emerald-700">
                        <Check size={11} /> Within policy
                      </span>
                    )}
                  </td>
                  <td className={`${cell} text-right`}>
                    {i.amount != null && i.amount !== '' ? <b className="font-mono font-semibold tabular-nums text-ink">{inr(i.amount)}</b> : <span className="text-slate-400">—</span>}
                    {i.amountNote ? <div className="text-[11px] text-slate-500">{i.amountNote}</div> : null}
                  </td>
                  <td className={cell}>
                    {i.decided ? (
                      <DecidedPill decision={i.decided} />
                    ) : (
                      <>
                        <div className={`text-[12px] font-bold ${i.waitingTone === 'rose' ? 'text-rose-700' : i.waitingTone === 'amber' ? 'text-amber-700' : 'text-slate-600'}`}>
                          {i.waitingText}
                        </div>
                        {i.asked ? <div className="mt-0.5 text-[11px] text-slate-500">Asked {ago(i.asked)}</div> : null}
                        {i.passedOver?.length ? <div className="mt-0.5 text-[11px] font-bold text-orange-700">Passed to you</div> : null}
                      </>
                    )}
                  </td>
                  <td className={`${cell} pr-4 text-right`}>
                    <button
                      type="button"
                      onClick={() => setOpen(i.key)}
                      className={`inline-flex h-8 items-center gap-1.5 rounded-lg border px-3 text-xs font-bold ${
                        i.decided ? 'border-slate-200 bg-white text-slate-600 hover:bg-slate-50' : 'border-brand bg-brand text-white hover:bg-brand/90'
                      }`}
                    >
                      <Eye size={13} /> {i.decided ? 'View' : 'Review'}
                    </button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {openItem ? (
        <ApprovalReviewModal
          item={openItem}
          onClose={() => setOpen(null)}
          onDecided={(key, outcome) => setDecided((prev) => ({ ...prev, [key]: outcome }))}
        />
      ) : null}
    </section>
  );
}
