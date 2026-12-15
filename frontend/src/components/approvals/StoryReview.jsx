import { AlertTriangle, Check } from 'lucide-react';

import { formatDate } from '../../utils/formatters';

/*
 * The review window every approval opens in (claims, travel requests, trip changes, relocation,
 * exceptions — chosen 15/12/2026 as the "story" review): one column read top to bottom in numbered
 * steps — who is asking, what it's for, where the money went against their limits, why anything is
 * outside policy, who decides — with the decision kept at the bottom of the window.
 */

const AVATAR = 'flex h-12 w-12 shrink-0 items-center justify-center rounded-full bg-brand/10 text-[15px] font-extrabold text-brand';

export const initials = (name) =>
  String(name || '?')
    .trim()
    .split(/\s+/)
    .slice(0, 2)
    .map((w) => w.charAt(0).toUpperCase())
    .join('') || '?';

/** ₹76,243.30 (whole rupees without paise). */
export const rupees = (value) => {
  const amount = Number(value || 0);
  const paise = Number.isInteger(amount) ? 0 : 2;
  return `₹${amount.toLocaleString('en-IN', { minimumFractionDigits: paise, maximumFractionDigits: 2 })}`;
};

/** A numbered step of the review. tone "amber" for what's outside policy. */
export function StorySection({ n, title, tone = 'plain', aside = null, children }) {
  const amber = tone === 'amber';
  return (
    <section
      aria-label={title}
      className={`rounded-2xl border px-5 py-[18px] ${amber ? 'border-amber-200 bg-amber-50/60' : 'border-slate-200 bg-white'}`}
    >
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <h3 className={`m-0 flex items-center gap-2 text-[11.5px] font-extrabold uppercase tracking-[0.07em] ${amber ? 'text-amber-800' : 'text-brand'}`}>
          <span
            className={`flex h-[22px] w-[22px] items-center justify-center rounded-full text-[11px] ${
              amber ? 'bg-amber-600 text-white' : 'bg-brand text-white'
            }`}
          >
            {amber ? <AlertTriangle size={12} /> : n}
          </span>
          {title}
        </h3>
        {aside}
      </div>
      <div className="flex flex-col gap-3">{children}</div>
    </section>
  );
}

/** The employee's impact level, large: what their limits and travel entitlements depend on. */
export function LevelBadge({ code, name }) {
  if (!code) return null;
  return (
    <div className="shrink-0 rounded-xl bg-brand px-4 py-2 text-center text-white" title={name || undefined}>
      <div className="text-[10px] font-bold uppercase tracking-[0.08em] text-white/70">Level</div>
      <div className="text-[22px] font-extrabold leading-tight">{code}</div>
    </div>
  );
}

/** Who is asking: name, designation, department, code, office, manager, level and this year's claims. */
export function EmployeeCard({ card, name, levelCode = null }) {
  const shown = card?.name || name || 'Employee';
  const role = [card?.designation, card?.department].filter(Boolean).join(' · ');
  const more = [card?.employee_code, card?.office_location, card?.manager_name ? `Reports to ${card.manager_name}` : null].filter(Boolean);
  const year = card?.this_year;
  return (
    <section aria-label="Who is asking" className="flex flex-wrap items-center gap-4 rounded-2xl border border-slate-200 bg-white px-5 py-4">
      <span className={AVATAR} aria-hidden="true">
        {initials(shown)}
      </span>
      <div className="min-w-[220px] flex-1">
        <div className="text-[19px] font-extrabold leading-tight text-ink">{shown}</div>
        {role ? <div className="mt-0.5 text-[13px] font-semibold text-slate-600">{role}</div> : null}
        {more.length ? <div className="mt-0.5 text-[12px] text-slate-500">{more.join(' · ')}</div> : null}
        {year ? (
          <div className="mt-1.5 text-[12px] text-slate-500">
            This year (since {formatDate(year.since)}): {year.claims} claim{year.claims === 1 ? '' : 's'} raised, {year.paid} paid
            {Number(year.paid_amount) ? ` (${rupees(year.paid_amount)})` : ''}
            {year.rejected ? `, ${year.rejected} rejected` : ''}.
          </div>
        ) : null}
      </div>
      <LevelBadge code={card?.impact_level_code || levelCode} name={card?.impact_level_name} />
    </section>
  );
}

const STEP_MARK = {
  done: 'bg-emerald-700 text-white',
  current: 'bg-amber-500 text-white ring-4 ring-amber-100',
  rejected: 'bg-rose-600 text-white',
  skipped: 'border-2 border-dashed border-slate-300 bg-white',
  cancelled: 'border-2 border-dashed border-slate-300 bg-white',
  todo: 'border-2 border-slate-200 bg-slate-50',
};

/** The approval route as steps across the window (the same items the route timelines use). */
export function RouteSteps({ items }) {
  return (
    <ol className="m-0 grid list-none grid-cols-[repeat(auto-fill,minmax(170px,1fr))] gap-2 p-0">
      {items.map((item) => (
        <li
          key={item.key}
          className={`min-w-0 rounded-xl border px-3 py-2.5 ${
            item.state === 'current' ? 'border-amber-300 bg-amber-50' : item.state === 'rejected' ? 'border-rose-200 bg-rose-50' : 'border-slate-200 bg-white'
          }`}
        >
          <div className="flex items-center gap-2">
            <span className={`flex h-[18px] w-[18px] shrink-0 items-center justify-center rounded-full ${STEP_MARK[item.state] || STEP_MARK.todo}`}>
              {item.state === 'done' ? <Check size={11} strokeWidth={4} /> : null}
            </span>
            <span
              className={`min-w-0 text-[12.5px] font-bold ${
                item.state === 'skipped' || item.state === 'cancelled' ? 'text-slate-500 line-through' : 'text-ink'
              }`}
            >
              {item.title}
            </span>
          </div>
          {item.sub ? <div className="mt-1 text-[11.5px] leading-snug text-slate-500">{item.sub}</div> : null}
          {item.detail ? <div className="mt-0.5 break-words text-[11.5px] italic leading-snug text-slate-500">&ldquo;{item.detail}&rdquo;</div> : null}
        </li>
      ))}
    </ol>
  );
}

/**
 * Where the money went: each line claimed against what the employee's level allows. rows:
 * [{ key, label, sub, claimed, limit (null = no limit), flagged, note }].
 */
export function MoneyTable({ rows, levelCode }) {
  const total = rows.reduce((sum, r) => sum + Number(r.claimed || 0), 0);
  const limited = rows.filter((r) => r.limit != null);
  const over = rows.reduce((sum, r) => sum + (r.limit != null ? Math.max(Number(r.claimed || 0) - Number(r.limit), 0) : 0), 0);
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[560px] border-separate border-spacing-0 text-[13px]">
        <thead>
          <tr className="text-left text-[10.5px] font-bold uppercase tracking-[0.06em] text-slate-500">
            <th scope="col" className="w-[40%] border-b border-slate-200 py-2 pr-3">Spent on</th>
            <th scope="col" className="w-[18%] border-b border-slate-200 py-2 pr-3 text-right">Claimed</th>
            <th scope="col" className="w-[18%] border-b border-slate-200 py-2 pr-3 text-right">{levelCode ? `${levelCode} allows` : 'Allowed'}</th>
            <th scope="col" className="w-[24%] border-b border-slate-200 py-2 text-right">Against policy</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => {
            const excess = r.limit != null ? Number(r.claimed || 0) - Number(r.limit) : null;
            const times = r.limit && excess > 0 ? Number(r.claimed) / Number(r.limit) : null;
            return (
              <tr key={r.key} className={r.flagged ? 'bg-amber-50/70' : ''}>
                <td className="border-b border-slate-100 py-2.5 pl-2 pr-3 align-top">
                  <div className="font-bold text-ink">{r.label}</div>
                  {r.sub ? <div className="mt-0.5 text-[11.5px] text-slate-500">{r.sub}</div> : null}
                </td>
                <td className="border-b border-slate-100 py-2.5 pr-3 text-right align-top font-mono tabular-nums text-ink">{rupees(r.claimed)}</td>
                <td className="border-b border-slate-100 py-2.5 pr-3 text-right align-top font-mono tabular-nums text-slate-600">
                  {r.limit != null ? rupees(r.limit) : <span className="font-sans text-[12px] text-slate-400">No limit</span>}
                </td>
                <td className="border-b border-slate-100 py-2.5 pr-2 text-right align-top">
                  {excess != null && excess > 0 ? (
                    <span className="inline-flex items-center gap-1 rounded-full bg-amber-100 px-2 py-0.5 text-[11.5px] font-extrabold text-amber-800">
                      {times >= 1.1 ? `${times.toFixed(1)}× · ` : ''}+{rupees(excess)}
                    </span>
                  ) : r.flagged ? (
                    <span className="inline-flex items-center gap-1 rounded-full bg-amber-100 px-2 py-0.5 text-[11.5px] font-extrabold text-amber-800">
                      {r.note || 'Outside policy'}
                    </span>
                  ) : (
                    <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2 py-0.5 text-[11.5px] font-bold text-emerald-700">
                      <Check size={11} /> {r.note || 'Within policy'}
                    </span>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
        <tfoot>
          <tr className="font-extrabold text-ink">
            <td className="border-t-2 border-ink py-2.5 pl-2 pr-3">Total</td>
            <td className="border-t-2 border-ink py-2.5 pr-3 text-right font-mono tabular-nums">{rupees(total)}</td>
            <td className="border-t-2 border-ink py-2.5 pr-3 text-right font-mono tabular-nums text-slate-600">
              {limited.length ? rupees(limited.reduce((sum, r) => sum + Number(r.limit), 0)) : '—'}
            </td>
            <td className={`border-t-2 border-ink py-2.5 pr-2 text-right tabular-nums ${over > 0 ? 'text-amber-800' : 'text-emerald-700'}`}>
              {over > 0 ? `+${rupees(over)} over` : 'Within limits'}
            </td>
          </tr>
        </tfoot>
      </table>
    </div>
  );
}

/** A short "label: value" row of facts, for the trip / move. facts: [{ label, value }] (empty values left out). */
export function FactLine({ facts }) {
  const shown = facts.filter((f) => f && f.value != null && f.value !== '');
  if (!shown.length) return null;
  return (
    <dl className="m-0 grid grid-cols-[repeat(auto-fill,minmax(150px,1fr))] gap-2">
      {shown.map((f) => (
        <div key={f.label} className="min-w-0 rounded-[10px] bg-slate-50 px-3 py-2">
          <dt className="text-[10.5px] font-semibold text-slate-500">{f.label}</dt>
          <dd className="m-0 mt-0.5 break-words text-[13px] font-extrabold text-ink">{f.value}</dd>
          {f.hint ? <dd className="m-0 text-[11px] text-slate-500">{f.hint}</dd> : null}
        </div>
      ))}
    </dl>
  );
}
