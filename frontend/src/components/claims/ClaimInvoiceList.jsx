import { ChevronDown, Eye, ReceiptIndianRupee } from 'lucide-react';
import { useState } from 'react';

import InvoicePreviewDrawer from '../ui/InvoicePreviewDrawer';
import { reimbursementApi } from '../../services/reimbursementApi';
import { formatDate } from '../../utils/formatters';

const inr = (value) =>
  `₹${Number(value || 0).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

const valueOf = (field) => String(field?.final_value || field?.original_value || '').trim();

// What was read off a bill, as an approver reads it: who and when on one side, the money on the
// other. Fields left blank are listed once ("Not on the bill") instead of a row of dashes each.
const DETAIL_FIELDS = [
  ['vendor_name', 'Vendor'],
  ['invoice_number', 'Invoice no.'],
  ['invoice_date', 'Invoice date'],
  ['payment_mode', 'Paid by'],
  ['place_of_supply', 'Place of supply'],
  ['supplier_gstin', 'Supplier GSTIN'],
  ['company_gstin', 'Company GSTIN'],
  ['nights', 'Nights'],
];
const TAX_FIELDS = [
  ['cgst', 'CGST'],
  ['sgst', 'SGST'],
  ['igst', 'IGST'],
  ['other_tax', 'Other tax'],
];

const isZero = (text) => text !== '' && Number(text) === 0;

/** Money as shown: ₹1,590.00 for rupees, "USD 120.00" for a foreign bill. */
const money = (text, currency) => {
  const number = Number(String(text).replace(/,/g, ''));
  if (text === '' || Number.isNaN(number)) return text || '—';
  const amount = number.toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return !currency || currency === 'INR' ? `₹${amount}` : `${currency} ${amount}`;
};

/** Splits what was read off a bill into rows to show and the fields left blank. */
export function billReading(fields) {
  const byKey = Object.fromEntries((fields || []).map((field) => [field.field_key, valueOf(field)]));
  const currency = (byKey.currency || 'INR').toUpperCase();
  const missing = [];
  const details = [];
  DETAIL_FIELDS.forEach(([key, label]) => {
    if (!(key in byKey)) return;
    const text = byKey[key];
    if (!text) {
      if (key !== 'nights') missing.push(label);
      return;
    }
    details.push([label, key === 'invoice_date' ? formatDate(text) || text : text]);
  });
  const amounts = [];
  if (byKey.total_taxable_value && byKey.total_taxable_value !== byKey.grand_total) {
    amounts.push(['Taxable value', money(byKey.total_taxable_value, currency)]);
  }
  TAX_FIELDS.forEach(([key, label]) => {
    if (byKey[key] && !isZero(byKey[key])) amounts.push([label, money(byKey[key], currency)]);
  });
  const total = byKey.grand_total ? money(byKey.grand_total, currency) : null;
  const inRupees =
    currency !== 'INR' && byKey.grand_total_inr_estimate ? money(byKey.grand_total_inr_estimate, 'INR') : null;
  const noTax = TAX_FIELDS.every(([key]) => !byKey[key] || isZero(byKey[key]));
  return { details, amounts, total, inRupees, noTax, missing, currency };
}

function Rows({ rows }) {
  return rows.map(([label, value]) => (
    <div key={label} className="flex items-baseline justify-between gap-3 py-1">
      <dt className="shrink-0 text-slate-500">{label}</dt>
      <dd className="m-0 min-w-0 break-words text-right font-semibold text-ink">{value}</dd>
    </div>
  ));
}

function BillReading({ extraction, remarks, who }) {
  const reading = billReading(extraction.fields);
  const items = extraction.line_items || [];
  return (
    <div className="flex flex-col gap-3 border-t border-line bg-slate-50/60 px-3.5 py-3 text-xs">
      {remarks ? (
        <figure className="m-0 rounded-r-lg border-l-[3px] border-brand bg-white px-3 py-2">
          <blockquote className="m-0 whitespace-pre-line break-words text-[12.5px] text-ink">{remarks}</blockquote>
          <figcaption className="mt-0.5 text-[11px] text-slate-500">
            {who ? `${String(who).trim().split(/\s+/)[0]}'s remarks` : "Employee's remarks"}
          </figcaption>
        </figure>
      ) : null}
      <div className="grid gap-3 sm:grid-cols-2">
        <section className="rounded-lg border border-line bg-white px-3 py-2">
          <h4 className="m-0 mb-1 text-[10.5px] font-bold uppercase tracking-wider text-slate-400">Bill details</h4>
          {reading.details.length ? (
            <dl className="m-0 divide-y divide-line/60">
              <Rows rows={reading.details} />
            </dl>
          ) : (
            <p className="m-0 py-1 text-slate-500">Nothing else was read off this bill. Use Preview.</p>
          )}
        </section>
        <section className="rounded-lg border border-line bg-white px-3 py-2">
          <h4 className="m-0 mb-1 text-[10.5px] font-bold uppercase tracking-wider text-slate-400">Amount</h4>
          <dl className="m-0 divide-y divide-line/60">
            <Rows rows={reading.amounts} />
            {reading.total ? (
              <div className="flex items-baseline justify-between gap-3 py-1.5">
                <dt className="font-bold text-ink">Total</dt>
                <dd className="m-0 font-mono text-[13px] font-bold tabular-nums text-ink">{reading.total}</dd>
              </div>
            ) : null}
            {reading.inRupees ? (
              <Rows rows={[['In rupees', reading.inRupees]]} />
            ) : null}
          </dl>
          {reading.noTax ? <p className="m-0 mt-1 text-[11px] text-slate-400">No tax shown on the bill</p> : null}
        </section>
      </div>
      {items.length > 1 ? (
        <section className="rounded-lg border border-line bg-white px-3 py-2">
          <h4 className="m-0 mb-1 text-[10.5px] font-bold uppercase tracking-wider text-slate-400">Items</h4>
          <ul className="m-0 list-none divide-y divide-line/60 p-0">
            {items.map((item) => (
              <li key={item.id} className="flex items-baseline justify-between gap-3 py-1">
                <span className="min-w-0">
                  <span className="block break-words text-ink">{item.description || 'Item'}</span>
                  {item.category_name ? <span className="text-[11px] text-slate-500">{item.category_name}</span> : null}
                </span>
                <span className="shrink-0 font-mono font-semibold tabular-nums text-ink">
                  {money(String(item.total_amount ?? ''), reading.currency)}
                </span>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
      {reading.missing.length ? (
        <p className="m-0 text-[11px] text-slate-400">
          <span className="font-semibold">Not on the bill:</span> {reading.missing.join(' · ')}
        </p>
      ) : null}
    </div>
  );
}

/** What a bill is for: its expense categories (Hotel, Food…) and, on a hotel bill, its nights. */
export function invoicePurpose(invoice) {
  const names = (invoice.categories || []).join(', ');
  const nights = invoice.nights ? `${invoice.nights} night${Number(invoice.nights) === 1 ? '' : 's'}` : '';
  return [names, nights].filter(Boolean).join(' · ');
}

/**
 * A claim's bills as its approvers read them (GET /claims/:id → linked_invoices): what each one is
 * for, then vendor · invoice no. · date, its amount and the employee's remarks. Preview opens the
 * bill beside what was read off it; opening a row lists every field read. Used by the claim
 * review window and Exception Requests.
 */
export default function ClaimInvoiceList({ invoices, employeeName }) {
  const [expandedId, setExpandedId] = useState(null);
  const [extractions, setExtractions] = useState({});
  const [loadingId, setLoadingId] = useState(null);
  const [preview, setPreview] = useState(null);

  const toggle = async (invoice) => {
    if (expandedId === invoice.id) {
      setExpandedId(null);
      return;
    }
    if (!extractions[invoice.id]) {
      setLoadingId(invoice.id);
      try {
        const res = await reimbursementApi.invoiceExtraction(invoice.id);
        setExtractions((prev) => ({ ...prev, [invoice.id]: res.data }));
      } catch {
        setExtractions((prev) => ({ ...prev, [invoice.id]: { fields: [], failed: true } }));
      } finally {
        setLoadingId(null);
      }
    }
    setExpandedId(invoice.id);
  };

  if (!invoices?.length) return <p className="text-sm text-slate-500">No invoices linked.</p>;

  return (
    <>
      <ul className="m-0 flex list-none flex-col gap-2 p-0">
        {invoices.map((invoice) => {
          const open = expandedId === invoice.id;
          const purpose = invoicePurpose(invoice);
          const title = purpose || invoice.vendor_name || invoice.original_filename;
          const about = [
            purpose ? invoice.vendor_name || invoice.original_filename : null,
            invoice.invoice_number ? `No. ${invoice.invoice_number}` : null,
            invoice.invoice_date ? formatDate(invoice.invoice_date) : null,
          ].filter(Boolean);
          const extraction = extractions[invoice.id];
          return (
            <li key={invoice.id} className="overflow-hidden rounded-xl border border-line">
              <div className={`flex items-stretch ${open ? 'bg-brand/5' : 'bg-white hover:bg-slate-50'}`}>
                <button
                  type="button"
                  aria-expanded={open}
                  onClick={() => toggle(invoice)}
                  className="flex min-w-0 flex-1 items-center gap-2.5 py-2.5 pl-3.5 pr-2 text-left"
                >
                  <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-slate-100 text-slate-500">
                    <ReceiptIndianRupee size={15} />
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-[13px] font-bold text-ink" title={title}>
                      {title}
                    </span>
                    {about.length ? (
                      <span className="block truncate text-[11.5px] text-slate-500" title={about.join(' · ')}>
                        {about.join(' · ')}
                      </span>
                    ) : null}
                    {invoice.remarks && !open ? (
                      <span className="block truncate text-[11.5px] italic text-slate-500" title={invoice.remarks}>
                        Remarks: {invoice.remarks}
                      </span>
                    ) : null}
                  </span>
                  {invoice.total_amount != null ? (
                    <span className="shrink-0 font-mono text-[12.5px] font-semibold tabular-nums text-ink">
                      {inr(invoice.total_amount)}
                    </span>
                  ) : null}
                  <ChevronDown
                    size={15}
                    className={`shrink-0 text-slate-400 transition-transform duration-200 ${open ? 'rotate-180 text-brand' : ''}`}
                  />
                </button>
                <button
                  type="button"
                  onClick={() => setPreview(invoice)}
                  className="inline-flex shrink-0 items-center gap-1 border-l border-line/70 px-3 text-xs font-bold text-brand hover:bg-brand/5"
                  title="Open the bill beside what was read off it"
                >
                  <Eye size={13} /> Preview
                </button>
              </div>
              {loadingId === invoice.id ? (
                <p className="border-t border-line px-3.5 py-2 text-xs text-slate-400">Loading what was read off the bill…</p>
              ) : null}
              {open && extraction ? (
                extraction.failed ? (
                  <p className="border-t border-line px-3.5 py-2.5 text-xs text-slate-500">
                    What was read off this bill couldn&apos;t be loaded. Use Preview.
                  </p>
                ) : (
                  <BillReading extraction={extraction} remarks={invoice.remarks} who={employeeName} />
                )
              ) : null}
            </li>
          );
        })}
      </ul>
      <InvoicePreviewDrawer open={Boolean(preview)} onClose={() => setPreview(null)} invoice={preview} />
    </>
  );
}
