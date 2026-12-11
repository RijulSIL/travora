import { ChevronDown, Eye, ReceiptIndianRupee } from 'lucide-react';
import { useState } from 'react';

import InvoicePreviewDrawer from '../ui/InvoicePreviewDrawer';
import { reimbursementApi } from '../../services/reimbursementApi';
import { formatDate } from '../../utils/formatters';

const inr = (value) =>
  `₹${Number(value || 0).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

/** An extracted invoice field's value as shown: the invoice date as DD/MM/YYYY. */
const fieldText = (field) => {
  const value = field.final_value || field.original_value;
  return (field.field_key === 'invoice_date' && formatDate(value)) || value || '—';
};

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
export default function ClaimInvoiceList({ invoices }) {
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
                <div className="border-t border-line text-xs">
                  {invoice.remarks ? (
                    <div className="border-b border-line bg-sky-50 px-3.5 py-2.5 text-sky-950">
                      <span className="font-bold">Employee&apos;s remarks: </span>
                      <span className="whitespace-pre-line break-words">{invoice.remarks}</span>
                    </div>
                  ) : null}
                  {extraction.failed ? (
                    <p className="px-3.5 py-2.5 text-slate-500">What was read off this bill couldn&apos;t be loaded. Use Preview.</p>
                  ) : (
                    <table className="w-full">
                      <thead>
                        <tr className="bg-slate-50 text-center text-[11px] font-bold uppercase tracking-wide text-slate-400">
                          <th className="px-3.5 py-2">Field</th>
                          <th className="px-3.5 py-2">Value</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-line/70 bg-white">
                        {(extraction.fields || []).map((field) => (
                          <tr key={field.id} className="hover:bg-slate-50/60">
                            <td className="px-3.5 py-2 text-center font-medium capitalize text-slate-600">
                              {field.field_key.replace(/_/g, ' ')}
                            </td>
                            <td className="px-3.5 py-2 text-center font-semibold text-ink">{fieldText(field)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  )}
                </div>
              ) : null}
            </li>
          );
        })}
      </ul>
      <InvoicePreviewDrawer open={Boolean(preview)} onClose={() => setPreview(null)} invoice={preview} />
    </>
  );
}
