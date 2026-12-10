import { AlertTriangle, ArrowLeft, Check, CheckCircle2, ChevronDown, Download, Info, Lock, X } from 'lucide-react';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';

import DateInput from '../components/ui/DateInput';
import PdfPages from '../components/ui/PdfPages';
import { useSetPageTitle } from '../context/PageTitleContext';
import { useAsyncAction } from '../hooks/useAsyncAction';
import useToast from '../hooks/useToast';
import { reimbursementApi } from '../services/reimbursementApi';
import { formatDate } from '../utils/formatters';

const FIELD_LABELS = {
  vendor_name: 'Vendor',
  supplier_gstin: 'Supplier GSTIN',
  company_gstin: 'Company GSTIN',
  invoice_number: 'Invoice number',
  invoice_date: 'Invoice date',
  place_of_supply: 'Place of supply',
  payment_mode: 'Payment mode',
  currency: 'Currency',
  grand_total: 'Total',
  grand_total_inr_estimate: 'Rupee amount',
  total_taxable_value: 'Taxable value',
  cgst: 'CGST',
  sgst: 'SGST',
  igst: 'IGST',
  other_tax: 'Other tax',
  expense_category: 'Expense category',
  nights: 'Nights stayed',
};
const FIELD_HINTS = { other_tax: 'e.g. foreign VAT or sales tax' };

// Review asks for just the total (and on a foreign bill the rupee amount being claimed — it only
// exists there) plus the expense category; for hotel room rent on a travel bill, the nights
// stayed; under Others, remarks saying what it was for. Everything else read off the bill is
// optional: it can be corrected but never holds the review back. Kept the same as the backend's
// REQUIRED_INVOICE_FIELD_KEYS, _asks_nights and _needs_remarks.
const REQUIRED_FIELD_KEYS = new Set(['grand_total', 'grand_total_inr_estimate']);
const isOptional = (k) => !REQUIRED_FIELD_KEYS.has(k);
// Shown in "What you're claiming" instead: the bill-level category label is replaced by the
// Expense category picker (which sets each line's), and the nights appear there for hotel bills.
const HIDDEN_FIELD_KEYS = new Set(['expense_category', 'nights']);
const REMARKS_MAX = 1000;
// A bill with no nights value yet (an older or unread one): saved as a new field once typed in.
const NEW_NIGHTS_FIELD = { id: 'nights-new', field_key: 'nights', confidence: 0, original_value: '', final_value: null };
const OTHERS_NAMES = new Set(['other', 'others']);

/** A hotel bill's nights: a whole number, 1 or more. */
function isWholeNights(value) {
  const text = String(value ?? '').trim();
  const n = Number(text);
  return text !== '' && Number.isInteger(n) && n >= 1;
}

const MONEY_FIELD_KEYS = new Set([
  'grand_total',
  'grand_total_inr_estimate',
  'total_taxable_value',
  'cgst',
  'sgst',
  'igst',
  'other_tax',
]);

// Where each value is shown. The two totals sit in the Amount card; everything else in groups.
const AMOUNT_KEYS = ['grand_total', 'grand_total_inr_estimate'];
const TAX_KEYS = new Set(['total_taxable_value', 'cgst', 'sgst', 'igst', 'other_tax']);
const GROUPS = [
  { key: 'details', title: 'Invoice details', match: (k) => !TAX_KEYS.has(k) && !AMOUNT_KEYS.includes(k) && !HIDDEN_FIELD_KEYS.has(k) },
  { key: 'tax', title: 'Tax', note: 'in ₹', match: (k) => TAX_KEYS.has(k) },
];
const NOTE_TONE = {
  ok: { className: 'text-emerald-700', icon: Check },
  warn: { className: 'text-amber-700', icon: AlertTriangle },
  info: { className: 'text-slate-500', icon: Info },
};

/** How a category reads in the picker: a ride's mode under Local Conveyance. */
function optionLabel(option) {
  return option.parent ? `${option.parent} · ${option.name}` : option.name;
}

const ZOOM_STEPS = [50, 75, 100, 125, 150, 200, 250];
const CATEGORY_LABEL = { TRAVEL: 'travel invoice', GENERAL: 'general invoice', RELOCATION: 'relocation invoice' };

function confidenceTone(confidence) {
  const value = Number(confidence);
  if (value > 90) return 'green';
  if (value >= 60) return 'yellow';
  if (value > 0) return 'orange';
  return 'red';
}

function normalizeStr(v) {
  return String(v ?? '').trim();
}

/** The invoice, drawn as clean pages (PDF) or shown as is (image), with zoom.
 * Returns the zoom/download controls and the body separately so the page can lay them out. */
function useDocumentView({ blob, contentType, filename, emptyText }) {
  const [zoom, setZoom] = useState(null);
  const [fitZoom, setFitZoom] = useState(100);
  const [pageCount, setPageCount] = useState(null);
  const [pdfFailed, setPdfFailed] = useState(false);
  const [url, setUrl] = useState('');
  const isPdf = (contentType || '').toLowerCase().includes('pdf') || (filename || '').toLowerCase().endsWith('.pdf');

  useEffect(() => {
    setZoom(null);
    setPdfFailed(false);
    setPageCount(null);
    if (!blob) {
      setUrl('');
      return undefined;
    }
    const u = URL.createObjectURL(blob);
    setUrl(u);
    return () => URL.revokeObjectURL(u);
  }, [blob]);

  const current = zoom ?? (isPdf && !pdfFailed ? fitZoom : 100);
  const zoomUp = ZOOM_STEPS.find((z) => z > current) ?? null;
  const zoomDown = [...ZOOM_STEPS].reverse().find((z) => z < current) ?? null;
  const btn =
    'flex h-7 w-7 items-center justify-center rounded-lg border border-slate-200 bg-white font-extrabold text-slate-700 hover:bg-slate-50 disabled:opacity-40';

  return { url, isPdf, pageCount, controls: url ? (
    <div className="inline-flex items-center gap-1">
      <button type="button" aria-label="Zoom out" disabled={zoomDown == null} onClick={() => setZoom(zoomDown)} className={btn}>
        −
      </button>
      <button
        type="button"
        onClick={() => setZoom(null)}
        className="min-w-[44px] text-center text-[11.5px] font-bold tabular-nums text-slate-500"
        title="Fit to width"
      >
        {zoom == null ? 'Fit' : `${zoom}%`}
      </button>
      <button type="button" aria-label="Zoom in" disabled={zoomUp == null} onClick={() => setZoom(zoomUp)} className={btn}>
        +
      </button>
      <a href={url} download={filename || 'document'} className={`${btn} ml-1.5`} title="Download" aria-label="Download">
        <Download size={14} />
      </a>
    </div>
  ) : null, body: !blob ? (
    <div className="flex h-full items-center justify-center p-6 text-center text-[12.5px] text-slate-500">{emptyText}</div>
  ) : !url ? null : isPdf && !pdfFailed ? (
    <PdfPages blob={blob} zoom={zoom} onPageCount={setPageCount} onFitZoom={setFitZoom} onError={() => setPdfFailed(true)} />
  ) : isPdf ? (
    <iframe key={zoom ?? 'fit'} title={filename || 'Document'} src={`${url}#toolbar=0&navpanes=0&zoom=${zoom ?? 'page-width'}`} className="block h-full w-full border-0" />
  ) : (
    <div className="h-full overflow-auto p-4">
      <img
        src={url}
        alt={filename || 'Document'}
        style={zoom ? { width: `${zoom}%`, maxWidth: 'none' } : undefined}
        className={`mx-auto rounded-[3px] bg-white shadow-[0_2px_10px_rgba(15,23,42,.12)] ${zoom ? '' : 'max-w-full'}`}
      />
    </div>
  ) };
}

export default function InvoiceReview() {
  const { invoiceId } = useParams();
  useSetPageTitle('Review invoice');
  return <InvoiceReviewBody invoiceId={invoiceId} />;
}

/**
 * The review itself: the document beside what we read. On its own page it goes back to the
 * invoices after saving. `embedded` (opened over a claim form, see ClaimWizardStepEvidence)
 * swaps the links out for a close button and hands the saved invoice to `onSaved` instead.
 */
export function InvoiceReviewBody({ invoiceId, embedded = false, intro = '', onSaved, onClose }) {
  const navigate = useNavigate();
  const { showToast } = useToast();
  const [invoice, setInvoice] = useState(null);
  const [values, setValues] = useState({});
  const [initialValues, setInitialValues] = useState({});
  const [showSuccessModal, setShowSuccessModal] = useState(false);
  const [originals, setOriginals] = useState({});
  const [actionState, setActionState] = useState({});
  const [duplicateAcknowledged, setDuplicateAcknowledged] = useState(false);
  const [invoiceBlob, setInvoiceBlob] = useState(null);
  const [previewError, setPreviewError] = useState('');
  const [moreOpen, setMoreOpen] = useState(false);
  // Each line's expense category (its policy bucket), by line id, and the bill's remarks.
  const [lineCategories, setLineCategories] = useState({});
  const [initialLineCategories, setInitialLineCategories] = useState({});
  const [remarks, setRemarks] = useState('');

  const resetFromResponse = useCallback((data) => {
    setInvoice(data);
    setDuplicateAcknowledged(Boolean(data.duplicate_acknowledged));
    const nextValues = {};
    const nextInitial = {};
    const nextOriginals = {};
    const nextAction = {};
    for (const field of data.fields) {
      const tone = confidenceTone(field.confidence);
      const display = field.final_value ?? field.original_value ?? '';
      nextValues[field.field_key] = display;
      nextInitial[field.field_key] = display;
      nextOriginals[field.field_key] = field.original_value ?? '';
      if (tone === 'green') {
        nextAction[field.field_key] = 'auto';
      } else if (field.confirmed_at) {
        const orig = normalizeStr(field.original_value);
        const fin = normalizeStr(field.final_value ?? field.original_value);
        nextAction[field.field_key] = fin !== orig ? 'edited' : 'confirmed';
      } else {
        nextAction[field.field_key] = 'pending';
      }
    }
    setValues(nextValues);
    setInitialValues(nextInitial);
    setOriginals(nextOriginals);
    setActionState(nextAction);
    const categories = Object.fromEntries((data.line_items || []).map((item) => [item.id, item.category_name || '']));
    setLineCategories(categories);
    setInitialLineCategories(categories);
    setRemarks(data.remarks || '');
  }, []);

  const { run: load, loading } = useAsyncAction(async () => {
    const response = await reimbursementApi.invoiceExtraction(invoiceId);
    resetFromResponse(response.data);
  });

  const { run: save, loading: saving, error } = useAsyncAction(async () => {
    const hasNightsField = invoice.fields.some((field) => field.field_key === 'nights');
    const fieldsToSave = hasNightsField || !normalizeStr(values.nights) ? invoice.fields : [...invoice.fields, NEW_NIGHTS_FIELD];
    const fieldsPayload = fieldsToSave.map((field) => {
      const tone = confidenceTone(field.confidence);
      const finalValue = normalizeStr(values[field.field_key]);
      const state = actionState[field.field_key] || 'pending';
      let confirmed = false;
      if (tone === 'green') {
        confirmed = true;
      } else if (tone === 'yellow') {
        confirmed = state === 'confirmed' || state === 'edited';
      } else if (tone === 'orange' || tone === 'red') {
        confirmed = state === 'edited' || state === 'confirmed';
      }
      return {
        field_key: field.field_key,
        final_value: finalValue,
        confirmed,
      };
    });
    const saved = await reimbursementApi.updateInvoiceFields(invoiceId, {
      duplicate_acknowledged: duplicateAcknowledged,
      fields: fieldsPayload,
      remarks: remarks.trim(),
      // Only lines moved to another category (the bucket they count toward on a claim).
      line_categories: (invoice.line_items || [])
        .filter((item) => lineCategories[item.id] && lineCategories[item.id] !== initialLineCategories[item.id])
        .map((item) => ({ line_item_id: item.id, category_name: lineCategories[item.id] })),
    });
    if (embedded) {
      showToast(saved.data?.status === 'REVIEWED' ? 'Review saved. The bill can go on this claim' : 'Review saved', 'success');
      onSaved?.(saved.data);
      return;
    }
    await load();
    showToast('Review saved successfully', 'success');
    setShowSuccessModal(true);
    setTimeout(() => {
      navigate('/invoices');
    }, 2000);
  });

  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [invoiceId]);

  // The invoice file, for the document view.
  useEffect(() => {
    if (!invoice?.id) return undefined;
    let mounted = true;
    setPreviewError('');
    setInvoiceBlob(null);
    reimbursementApi
      .invoiceFileBlob(invoice.id)
      .then((res) => {
        if (mounted) setInvoiceBlob(new Blob([res.data], { type: res.headers['content-type'] || invoice.content_type || 'application/octet-stream' }));
      })
      .catch(() => {
        if (mounted) setPreviewError('Could not load the invoice file. Try refreshing the page.');
      });
    return () => {
      mounted = false;
    };
  }, [invoice?.id, invoice?.content_type]);

  const isLocked = Boolean(invoice?.is_locked);

  const categoryOptions = useMemo(() => invoice?.category_options || [], [invoice]);
  const optionByName = useMemo(
    () => Object.fromEntries(categoryOptions.map((option) => [option.name.toLowerCase(), option])),
    [categoryOptions],
  );
  // A travel bill's lines must each sit in one of the policy's categories (a flagged line —
  // alcohol, tobacco — isn't claimed, so it doesn't matter). Kept the same as the backend's
  // _uncategorised_lines.
  const uncategorisedLines = useMemo(() => {
    if (!invoice || invoice.reimbursement_category !== 'TRAVEL' || !categoryOptions.length) return [];
    return (invoice.line_items || []).filter(
      (item) => !item.is_blacklisted && !optionByName[normalizeStr(lineCategories[item.id]).toLowerCase()],
    );
  }, [invoice, categoryOptions, optionByName, lineCategories]);

  // Lines that count toward a claim (a flagged one — alcohol, tobacco — isn't claimed), and what
  // their categories ask for: hotel room rent its nights, Others remarks saying what it was for.
  const claimedCategoryOptions = useMemo(
    () =>
      (invoice?.line_items || [])
        .filter((item) => !item.is_blacklisted)
        .map((item) => normalizeStr(lineCategories[item.id]).toLowerCase())
        .map((name) => optionByName[name] || { name, needs_remarks: OTHERS_NAMES.has(name) }),
    [invoice, lineCategories, optionByName],
  );
  const asksNights = claimedCategoryOptions.some((option) => option.asks_nights);
  const remarksRequired = claimedCategoryOptions.some((option) => option.needs_remarks);
  const nightsField = invoice?.fields?.find((f) => f.field_key === 'nights') || NEW_NIGHTS_FIELD;

  /** What still stops the review from being saved: the duplicate check, the total, the category,
   * the nights on a hotel bill, the remarks under Others. */
  const blockers = useMemo(() => {
    if (!invoice?.fields) return [];
    const out = [];
    if (invoice.duplicate_invoice_id && !duplicateAcknowledged) out.push({ key: 'duplicate', text: 'Confirm it isn’t a duplicate' });
    for (const field of invoice.fields) {
      if (isOptional(field.field_key)) continue;
      const tone = confidenceTone(field.confidence);
      const label = FIELD_LABELS[field.field_key] || field.field_key;
      const state = actionState[field.field_key] || 'pending';
      const val = normalizeStr(values[field.field_key]);
      const k = field.field_key;
      if (tone === 'red' && !val) out.push({ key: k, text: `Fill in ${label.toLowerCase()}` });
      if (tone === 'yellow' && state !== 'confirmed' && state !== 'edited') out.push({ key: k, text: `Check ${label.toLowerCase()}` });
      if (tone === 'orange') {
        if (!val) out.push({ key: k, text: `Fill in ${label.toLowerCase()}` });
        else if (state !== 'edited' && state !== 'confirmed') out.push({ key: k, text: `Check ${label.toLowerCase()} (it was hard to read)` });
      }
    }
    if (uncategorisedLines.length) out.push({ key: 'category', text: 'Pick the expense category' });
    if (asksNights) {
      const nights = normalizeStr(values.nights);
      const tone = confidenceTone(nightsField.confidence);
      const state = actionState.nights || 'pending';
      if (!nights) out.push({ key: 'nights', text: 'Fill in the nights stayed' });
      else if (!isWholeNights(nights)) out.push({ key: 'nights', text: 'Nights must be a whole number, 1 or more' });
      else if ((tone === 'yellow' || tone === 'orange') && state !== 'confirmed' && state !== 'edited') {
        out.push({ key: 'nights', text: 'Check the nights stayed' });
      }
    }
    if (remarksRequired && !remarks.trim()) out.push({ key: 'remarks', text: 'Say what the expense was for in the remarks' });
    return out;
  }, [invoice, values, actionState, duplicateAcknowledged, uncategorisedLines, asksNights, nightsField, remarksRequired, remarks]);
  const canSave = Boolean(invoice?.fields) && !isLocked && !blockers.length;

  const onFieldChange = (fieldKey, newValue, field) => {
    setValues((current) => ({ ...current, [fieldKey]: newValue }));
    const tone = confidenceTone(field.confidence);
    const init = normalizeStr(initialValues[fieldKey]);
    if (tone === 'yellow' && normalizeStr(newValue) !== init) {
      setActionState((s) => ({ ...s, [fieldKey]: 'edited' }));
    }
    if (tone === 'orange' || tone === 'red') {
      // Typed back to exactly what we read: that isn't a correction, so it waits for
      // "Looks right" again (rather than showing "Corrected" for an unchanged value).
      const changed = normalizeStr(newValue) !== normalizeStr(originals[fieldKey]);
      setActionState((s) => ({ ...s, [fieldKey]: changed ? 'edited' : 'pending' }));
    }
  };

  const confirmYellow = (fieldKey) => {
    setActionState((s) => ({ ...s, [fieldKey]: 'confirmed' }));
  };

  // grand_total is only actually in INR when the invoice's own currency is INR — for a
  // foreign invoice it holds the original-currency figure, so it must not get the ₹ glyph
  // (grand_total_inr_estimate, which always is INR, still does).
  const currencyField = invoice?.fields?.find((f) => f.field_key === 'currency');
  const currencyValue = normalizeStr(values.currency ?? currencyField?.final_value ?? currencyField?.original_value);
  const isForeignInvoice = Boolean(currencyValue) && !['INR', 'RS', 'RS.', 'RUPEE', 'RUPEES', '₹'].includes(currencyValue.toUpperCase());

  const invoiceDoc = useDocumentView({
    blob: invoiceBlob,
    contentType: invoice?.content_type,
    filename: invoice?.original_filename,
    emptyText: previewError || 'Loading the invoice…',
  });

  if (loading && !invoice) {
    return (
      <div className="flex h-64 flex-col items-center justify-center gap-2">
        <div className="h-8 w-8 animate-spin rounded-full border-4 border-slate-200 border-t-brand"></div>
        <p className="text-sm font-medium text-slate-600">Loading invoice details...</p>
      </div>
    );
  }

  if (!invoice) {
    return (
      <div className="rounded-lg border border-red-200 bg-red-50 p-6 text-center">
        <p className="text-sm font-semibold text-red-700">Invoice not found.</p>
        {embedded ? (
          <button type="button" onClick={onClose} className="mt-4 inline-flex items-center text-sm font-medium text-red-700 underline">
            Close
          </button>
        ) : (
          <Link className="mt-4 inline-flex items-center text-sm font-medium text-red-700 underline" to="/invoices">
            Back to uploads
          </Link>
        )}
      </div>
    );
  }

  const fieldByKey = Object.fromEntries(invoice.fields.map((f) => [f.field_key, f]));
  const blockingKeys = new Set(blockers.map((b) => b.key));

  /** How a value stands, in plain words: { tone, text, need, missing, action }. */
  const statusOf = (field) => {
    const k = field.field_key;
    const tone = confidenceTone(field.confidence);
    const state = actionState[k] || 'pending';
    const val = normalizeStr(values[k]);
    if (isLocked) return { tone: 'muted', text: 'Locked', icon: Lock };
    if (k === 'nights' && asksNights && !val) return { tone: 'rose', text: 'Not read, type it in', missing: true };
    if (k === 'nights' && asksNights && !isWholeNights(val)) return { tone: 'rose', text: 'A whole number, 1 or more' };
    if (isOptional(k) && !(k === 'nights' && asksNights)) {
      // Optional: never asks for a click, just says how it was read.
      if (val !== normalizeStr(initialValues[k])) return { tone: 'ok', text: 'Edited', icon: Check };
      if (tone === 'green') return { tone: 'muted', text: 'Read clearly', icon: Check };
      if (state === 'confirmed' || state === 'edited') return { tone: 'muted', text: 'Checked', icon: Check };
      if (!val) return { tone: 'muted', text: 'Not on the invoice?' };
      return { tone: 'muted', text: 'Not sure · fix it if wrong' };
    }
    if (tone === 'green') {
      return val !== normalizeStr(initialValues[k]) ? { tone: 'ok', text: 'Edited', icon: Check } : { tone: 'muted', text: 'Read clearly', icon: Check };
    }
    if (state === 'confirmed') return { tone: 'ok', text: 'Confirmed', icon: Check };
    if (state === 'edited') return { tone: 'ok', text: tone === 'red' ? 'Filled in' : 'Corrected', icon: Check };
    if (tone === 'yellow') return { tone: 'amber', text: 'Check this', need: true, action: () => confirmYellow(k) };
    if (tone === 'orange' && !val) return { tone: 'rose', text: 'Hard to read, fill it in', need: true };
    if (tone === 'orange') return { tone: 'rose', text: 'Hard to read, check it', need: true, action: () => confirmYellow(k) };
    if (!val) return { tone: 'rose', text: 'Missing, fill it in', missing: true };
    return { tone: 'muted', text: 'Couldn’t read · check it' };
  };
  const TONE_TEXT = { ok: 'text-emerald-700', amber: 'text-amber-700', rose: 'text-rose-700', muted: 'text-slate-400' };

  const renderInput = (field, { large = false } = {}) => {
    const k = field.field_key;
    if (k === 'invoice_date') {
      // Held as 'YYYY-MM-DD'; shown and typed as DD/MM/YYYY.
      return (
        <DateInput
          className={`w-full rounded-[9px] border border-slate-200 bg-white pl-2.5 text-ink outline-none transition-colors focus:border-brand disabled:cursor-not-allowed disabled:bg-slate-50 disabled:text-slate-500 ${
            large ? 'h-10 font-mono text-lg font-semibold' : 'h-[34px] text-[13px]'
          }`}
          value={values[k] ?? ''}
          onChange={(event) => onFieldChange(k, event.target.value, field)}
          disabled={isLocked}
          aria-label={FIELD_LABELS[k] || k}
        />
      );
    }
    const isMoney = MONEY_FIELD_KEYS.has(k) && !(k === 'grand_total' && isForeignInvoice);
    const prefix = k === 'grand_total' && isForeignInvoice ? currencyValue.toUpperCase() : isMoney ? '₹' : null;
    return (
      <div className="relative">
        {prefix ? (
          <span className={`pointer-events-none absolute inset-y-0 left-2.5 flex items-center text-slate-400 ${prefix.length > 1 ? 'text-[11px] font-bold' : 'text-[13px]'}`}>
            {prefix}
          </span>
        ) : null}
        <input
          className={`w-full rounded-[9px] border border-slate-200 bg-white pr-2.5 text-ink outline-none transition-colors focus:border-brand disabled:cursor-not-allowed disabled:bg-slate-50 disabled:text-slate-500 ${
            large ? 'h-10 font-mono text-lg font-semibold' : 'h-[34px] text-[13px]'
          } ${isMoney || prefix ? 'font-mono tabular-nums' : ''} ${prefix ? (prefix.length > 1 ? 'pl-11' : 'pl-6') : 'pl-2.5'}`}
          value={values[k] ?? ''}
          onChange={(event) => onFieldChange(k, event.target.value, field)}
          disabled={isLocked}
          aria-label={FIELD_LABELS[k] || k}
          placeholder={isOptional(k) ? 'Leave blank if not on the invoice' : ''}
        />
      </div>
    );
  };

  const renderStatus = (field, align = 'end') => {
    const s = statusOf(field);
    const Icon = s.icon;
    return (
      <div className={`flex items-center gap-1.5 whitespace-nowrap text-[11.5px] font-bold ${TONE_TEXT[s.tone]} ${align === 'end' ? 'justify-end' : ''}`}>
        {Icon ? <Icon size={12} /> : null}
        {s.text}
        {s.action ? (
          <button
            type="button"
            onClick={s.action}
            className="ml-0.5 h-7 rounded-lg border border-slate-200 bg-white px-2.5 text-[11.5px] font-bold text-slate-700 hover:bg-slate-50"
          >
            Looks right
          </button>
        ) : null}
      </div>
    );
  };

  // The bill's expense category: one for all its lines, or each line's own when they differ (a
  // hotel bill with room rent and food). Picking one for the bill moves every line to it.
  const lineItems = invoice.line_items || [];
  const claimedLines = lineItems.filter((item) => !item.is_blacklisted);
  const categoryNames = [
    ...new Set((claimedLines.length ? claimedLines : lineItems).map((item) => lineCategories[item.id]).filter(Boolean)),
  ];
  const isSplit = categoryNames.length > 1;
  const billCategory = isSplit ? '' : categoryNames[0] || '';
  const billOption = optionByName[billCategory.toLowerCase()];
  const readCategories = [...new Set(lineItems.map((item) => initialLineCategories[item.id]).filter(Boolean))];
  const categoryChanged = lineItems.some((item) => lineCategories[item.id] !== initialLineCategories[item.id]);
  const canPickCategory = categoryOptions.length > 0 && !isLocked && lineItems.length > 0;
  const setBillCategory = (name) => setLineCategories(Object.fromEntries(lineItems.map((item) => [item.id, name])));
  const setLineCategory = (id, name) => setLineCategories((current) => ({ ...current, [id]: name }));
  const nightsValue = normalizeStr(values.nights);

  // "What's left": duplicate, the total, the category — ticked off live.
  const amountKeys = AMOUNT_KEYS.filter((k) => fieldByKey[k]);
  const amountLeft = amountKeys.filter((k) => blockingKeys.has(k));
  const amountWasUnclear = amountKeys.some((k) => confidenceTone(fieldByKey[k].confidence) !== 'green');
  const label = (k) => (FIELD_LABELS[k] || k).toLowerCase();
  const todos = [
    invoice.duplicate_invoice_id
      ? {
          key: 'duplicate',
          done: duplicateAcknowledged,
          title: duplicateAcknowledged ? 'Checked: not a duplicate' : 'Possible duplicate',
          sub: `It matches invoice #${invoice.duplicate_invoice_id}. Tick if this is a separate bill.`,
          action: (
            <input
              type="checkbox"
              checked={duplicateAcknowledged}
              onChange={(event) => setDuplicateAcknowledged(event.target.checked)}
              disabled={isLocked}
              className="h-4 w-4 accent-brand"
              aria-label="This is a separate bill, not a duplicate"
            />
          ),
        }
      : null,
    amountKeys.length
      ? {
          key: 'amount',
          done: !amountLeft.length,
          title: amountLeft.length
            ? isForeignInvoice && amountLeft.includes('grand_total_inr_estimate')
              ? 'Confirm the rupee amount'
              : `Confirm the ${amountLeft.map(label).join(' and ')}`
            : isForeignInvoice
              ? 'Rupee amount confirmed'
              : amountWasUnclear
                ? 'Total confirmed'
                : 'Total read clearly',
          sub: isForeignInvoice
            ? `${currencyValue.toUpperCase()} ${normalizeStr(values.grand_total) || '—'} → ₹${normalizeStr(values.grand_total_inr_estimate) || '—'}`
            : `₹${normalizeStr(values.grand_total) || '—'}`,
        }
      : null,
    lineItems.length && categoryOptions.length
      ? {
          key: 'category',
          done: !uncategorisedLines.length,
          title: uncategorisedLines.length
            ? 'Pick the expense category'
            : isSplit
              ? 'Expense categories set'
              : `Expense category: ${billCategory || '—'}`,
          sub: uncategorisedLines.length
            ? 'It decides which policy limit the bill counts toward.'
            : isSplit
              ? categoryNames.join(', ')
              : billOption?.note || 'Change it if it’s wrong.',
        }
      : null,
    asksNights
      ? {
          key: 'nights',
          done: !blockingKeys.has('nights'),
          title: blockers.find((b) => b.key === 'nights')?.text || `Nights stayed: ${nightsValue}`,
          sub: 'The room rent limit is per night, so this sets the bill’s limit.',
        }
      : null,
    remarksRequired
      ? {
          key: 'remarks',
          done: !blockingKeys.has('remarks'),
          title: blockingKeys.has('remarks') ? 'Say what the expense was for' : 'Remarks written',
          sub: 'It’s under Others, so your approvers and Finance need to know what it was.',
        }
      : null,
  ].filter(Boolean);
  const doneCount = todos.filter((t) => t.done).length;

  const amountFields = AMOUNT_KEYS.map((k) => fieldByKey[k]).filter(Boolean);
  const vendor = normalizeStr(values.vendor_name) || invoice.original_filename;
  const invoiceDate = normalizeStr(values.invoice_date);
  // A bill that couldn't be read (reimbursement_service.UNREAD_BILL_NOTE; older bills carry its
  // earlier wording) only needs its total and category now.
  const extractionNote = !invoice.extraction_error || /^Non-INR currency detected/.test(invoice.extraction_error)
    ? null
    : /^This bill couldn't be read/.test(invoice.extraction_error)
      ? 'We couldn’t read this bill. Type in its total from the bill and pick its expense category.'
      : invoice.extraction_error;
  const doc = invoiceDoc;

  return (
    <section className="flex flex-col gap-3.5">
      <div>
        {embedded ? (
          <div className="flex min-w-0 items-center justify-between gap-2 text-xs text-slate-500">
            <span className="truncate">
              <b className="text-ink">Review the bill</b> · {invoice.original_filename}
            </span>
            <button
              type="button"
              onClick={onClose}
              aria-label="Close the review"
              title="Close (your changes here aren't saved)"
              className="grid h-8 w-8 flex-none place-items-center rounded-lg border border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
            >
              <X size={16} />
            </button>
          </div>
        ) : (
          <div className="flex min-w-0 items-center gap-1.5 text-xs text-slate-500">
            <Link to="/invoices" className="inline-flex items-center gap-1 font-bold text-brand hover:underline">
              <ArrowLeft size={13} /> Invoices
            </Link>
            <span>/</span>
            <span className="truncate">{invoice.original_filename}</span>
          </div>
        )}
        <div className="mt-0.5 flex flex-wrap items-end justify-between gap-3">
          <div className="min-w-0">
            <h1 className="truncate text-[21px] font-extrabold text-ink">{vendor}</h1>
            <p className="mt-0.5 text-[12.5px] text-slate-500">
              {[
                normalizeStr(values.invoice_number) ? `Invoice ${normalizeStr(values.invoice_number)}` : null,
                invoiceDate && !Number.isNaN(new Date(invoiceDate).getTime()) ? `dated ${formatDate(invoiceDate)}` : null,
                CATEGORY_LABEL[invoice.reimbursement_category],
                invoice.created_at ? `uploaded ${formatDate(invoice.created_at)}` : null,
              ]
                .filter(Boolean)
                .join(' · ')}
            </p>
          </div>
          <span
            className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-full px-2.5 py-[3px] text-[11.5px] font-bold ${
              isLocked ? 'bg-slate-100 text-slate-500' : invoice.status === 'REVIEWED' ? 'bg-emerald-50 text-emerald-700' : 'bg-amber-50 text-amber-700'
            }`}
          >
            {isLocked ? <Lock size={12} /> : invoice.status === 'REVIEWED' ? <Check size={12} /> : null}
            {isLocked ? `On ${invoice.linked_claim_reference || 'a claim'}` : invoice.status === 'REVIEWED' ? 'Reviewed' : 'Needs your review'}
          </span>
        </div>
      </div>

      {embedded && intro ? (
        <div className="flex items-start gap-2.5 rounded-xl border border-sky-200 bg-sky-50 px-3.5 py-2.5 text-[12.5px] text-sky-900" role="status">
          <AlertTriangle size={15} className="mt-0.5 flex-none text-sky-600" />
          <span>{intro}</span>
        </div>
      ) : null}

      {isLocked ? (
        <div className="flex items-start gap-2.5 rounded-xl border border-amber-200 bg-amber-50 px-3.5 py-3 text-[12.5px] text-amber-900">
          <Lock size={15} className="mt-0.5 flex-none text-amber-600" />
          <span>
            <b>Read only.</b> This invoice is on {invoice.linked_claim_reference || `claim #${invoice.linked_claim_id}`}, which is{' '}
            {String(invoice.linked_claim_status || '').replaceAll('_', ' ').toLowerCase()}, so it can&apos;t be changed. Re-upload the file on the
            Upload Invoices page to review it as a new invoice.
          </span>
        </div>
      ) : null}

      <div className="grid items-start gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.05fr)]">
        {/* Document */}
        <section
          aria-label="Invoice document"
          className={`flex h-[520px] flex-col overflow-hidden rounded-[14px] border border-slate-200 bg-white lg:sticky lg:max-h-[900px] ${
            embedded ? 'lg:top-0 lg:h-[calc(100vh-96px)]' : 'lg:top-[72px] lg:h-[calc(100vh-88px)]'
          }`}
        >
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 px-2.5 py-2">
            <span className="px-1.5 text-xs font-bold text-ink">Invoice</span>
            <div className="flex items-center gap-2">
              {doc.isPdf && doc.pageCount ? (
                <span className="text-[11.5px] font-semibold text-slate-500">
                  {doc.pageCount} page{doc.pageCount > 1 ? 's' : ''}
                </span>
              ) : null}
              {doc.controls}
            </div>
          </div>
          <div className="min-h-0 flex-1 bg-[#e9eeec]">{doc.body}</div>
        </section>

        {/* Review */}
        <div className="flex min-w-0 flex-col gap-3">
          <section aria-labelledby="todo-h" className="overflow-hidden rounded-[14px] border border-slate-200 bg-white">
            <div className="flex items-center justify-between gap-2 border-b border-slate-100 px-4 py-3">
              <h2 id="todo-h" className="text-[13.5px] font-extrabold text-ink">
                What&apos;s left
              </h2>
              <span className="text-xs text-slate-500">{isLocked ? 'Read only' : doneCount === todos.length ? 'All done' : `${doneCount} of ${todos.length} done`}</span>
            </div>
            <div className="h-1 bg-slate-100">
              <i className="block h-full bg-emerald-600 transition-all duration-200" style={{ width: `${todos.length ? (doneCount / todos.length) * 100 : 100}%` }} />
            </div>
            {!todos.length ? (
              <div className="grid grid-cols-[22px_minmax(0,1fr)] items-center gap-2.5 px-4 py-2.5">
                <span className="flex h-5 w-5 items-center justify-center rounded-full border-2 border-emerald-600 bg-emerald-600 text-white">
                  <Check size={12} strokeWidth={3} />
                </span>
                <div className="min-w-0">
                  <b className="block text-[13px] font-semibold text-slate-500">Nothing to check</b>
                  <span className="block text-xs text-slate-500">Everything on this invoice was read clearly.</span>
                </div>
              </div>
            ) : null}
            {todos.map((t) => (
              <div key={t.key} className="grid grid-cols-[22px_minmax(0,1fr)_auto] items-center gap-2.5 border-t border-slate-100 px-4 py-2.5 first:border-t-0">
                <span
                  className={`flex h-5 w-5 items-center justify-center rounded-full border-2 ${
                    t.done ? 'border-emerald-600 bg-emerald-600 text-white' : 'border-amber-500'
                  }`}
                >
                  {t.done ? <Check size={12} strokeWidth={3} /> : null}
                </span>
                <div className="min-w-0">
                  <b className={`block text-[13px] ${t.done ? 'font-semibold text-slate-500' : 'text-ink'}`}>{t.title}</b>
                  <span className="block truncate text-xs text-slate-500" title={t.sub}>
                    {t.sub}
                  </span>
                </div>
                <div>{t.action || null}</div>
              </div>
            ))}
          </section>

          <section aria-labelledby="claim-h" className="overflow-hidden rounded-[14px] border border-slate-200 bg-white">
            <div className="flex items-center justify-between gap-2 border-b border-slate-100 px-4 py-3">
              <h2 id="claim-h" className="text-[13.5px] font-extrabold text-ink">
                What you&apos;re claiming
              </h2>
              <span className="text-xs text-slate-500">{isForeignInvoice ? `Foreign invoice · ${currencyValue.toUpperCase()}` : 'In rupees'}</span>
            </div>
            {extractionNote ? (
              <div className="flex gap-2 border-b border-slate-100 bg-amber-50 px-4 py-2.5 text-xs text-amber-900" role="status">
                <AlertTriangle size={14} className="mt-px flex-none text-amber-600" />
                <span>{extractionNote}</span>
              </div>
            ) : null}
            {amountFields.length ? (
              <div className={`grid gap-3 px-4 py-3.5 ${amountFields.length > 1 ? 'sm:grid-cols-[minmax(0,1fr)_24px_minmax(0,1.2fr)] sm:items-start' : ''}`}>
                {amountFields.map((field, i) => (
                  <div key={field.field_key} className="contents">
                    {i > 0 ? <div className="hidden pt-8 text-center text-slate-400 sm:block">→</div> : null}
                    <div className="min-w-0">
                      <div className="mb-1 text-[10.5px] font-extrabold uppercase tracking-[0.07em] text-slate-400">
                        {field.field_key === 'grand_total_inr_estimate' ? 'You’re claiming, in ₹' : isForeignInvoice ? 'On the invoice' : 'Total on the invoice'}
                      </div>
                      {renderInput(field, { large: true })}
                      <div className="mt-1.5">{renderStatus(field, 'start')}</div>
                    </div>
                  </div>
                ))}
                {isForeignInvoice ? (
                  <p className="rounded-[9px] bg-slate-50 px-2.5 py-2 text-xs text-slate-500 sm:col-span-3">
                    Match the rupee amount to what your card or bank statement shows for this payment. That&apos;s what you&apos;ll be paid back.
                  </p>
                ) : null}
              </div>
            ) : null}

            {lineItems.length && categoryOptions.length ? (
              <div className="border-t border-slate-100 px-4 py-3.5">
                <label htmlFor="bill-category" className="mb-1 block text-[10.5px] font-extrabold uppercase tracking-[0.07em] text-slate-400">
                  Expense category <span className="font-semibold normal-case tracking-normal">· which policy limit it counts toward</span>
                </label>
                <select
                  id="bill-category"
                  value={isSplit ? '__split' : billCategory}
                  onChange={(event) => setBillCategory(event.target.value)}
                  disabled={!canPickCategory}
                  className={`h-10 w-full rounded-[9px] border bg-white px-2.5 text-[13.5px] font-semibold text-ink outline-none transition-colors focus:border-brand disabled:cursor-not-allowed disabled:bg-slate-50 disabled:text-slate-500 ${
                    uncategorisedLines.length && !isSplit ? 'border-rose-300' : 'border-slate-200'
                  }`}
                >
                  {!billCategory && !isSplit ? (
                    <option value="" disabled>
                      Pick a category
                    </option>
                  ) : null}
                  {isSplit ? (
                    <option value="__split" disabled>
                      Different for each line · set them under Line items
                    </option>
                  ) : null}
                  {billCategory && !billOption ? (
                    <option value={billCategory} disabled>
                      {billCategory} (not in the policy)
                    </option>
                  ) : null}
                  {categoryOptions.map((option) => (
                    <option key={option.name} value={option.name}>
                      {optionLabel(option)}
                    </option>
                  ))}
                </select>
                <div className="mt-1.5 space-y-1 text-[11.5px]">
                  {uncategorisedLines.length ? (
                    <p className="flex items-start gap-1.5 font-bold text-rose-700">
                      <AlertTriangle size={12} className="mt-0.5 flex-none" />
                      {isSplit
                        ? 'A line below isn’t in one of the policy’s categories. Pick one for it.'
                        : 'Pick the category this bill is for. It decides which limit it’s checked against.'}
                    </p>
                  ) : isSplit ? (
                    <p className="text-slate-500">
                      This bill&apos;s lines are in different categories (like room rent and food). Each counts toward its own limit. Change them under
                      Line items, or pick one here for the whole bill.
                    </p>
                  ) : billOption?.note ? (
                    (() => {
                      const tone = NOTE_TONE[billOption.note_tone] || NOTE_TONE.info;
                      const Icon = tone.icon;
                      return (
                        <p className={`flex items-start gap-1.5 font-bold ${tone.className}`}>
                          <Icon size={12} className="mt-0.5 flex-none" />
                          {billOption.note}
                        </p>
                      );
                    })()
                  ) : null}
                  {categoryChanged && readCategories.length && !isLocked ? (
                    <p className="text-slate-500">
                      We read it as {readCategories.join(', ')}.{' '}
                      <button type="button" onClick={() => setLineCategories(initialLineCategories)} className="font-bold text-brand hover:underline">
                        Undo
                      </button>
                    </p>
                  ) : null}
                </div>
              </div>
            ) : null}

            {asksNights ? (
              <div className="border-t border-slate-100 px-4 py-3.5">
                <label htmlFor="bill-nights" className="mb-1 block text-[10.5px] font-extrabold uppercase tracking-[0.07em] text-slate-400">
                  Nights stayed <span className="font-semibold normal-case tracking-normal">· the room rent limit is per night</span>
                </label>
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
                  <div className="relative w-[150px]">
                    <input
                      id="bill-nights"
                      inputMode="numeric"
                      value={values.nights ?? ''}
                      onChange={(event) => onFieldChange('nights', event.target.value, nightsField)}
                      disabled={isLocked}
                      className={`h-10 w-full rounded-[9px] border bg-white pl-2.5 pr-16 font-mono text-lg font-semibold tabular-nums text-ink outline-none transition-colors focus:border-brand disabled:cursor-not-allowed disabled:bg-slate-50 disabled:text-slate-500 ${
                        blockingKeys.has('nights') && (!nightsValue || !isWholeNights(nightsValue)) ? 'border-rose-300' : 'border-slate-200'
                      }`}
                    />
                    <span className="pointer-events-none absolute inset-y-0 right-2.5 flex items-center text-[12px] font-bold text-slate-400">
                      {nightsValue === '1' ? 'night' : 'nights'}
                    </span>
                  </div>
                  {renderStatus(nightsField, 'start')}
                </div>
                <p className="mt-1.5 text-[11.5px] text-slate-500">Count them from the check-in and check-out dates on the bill.</p>
              </div>
            ) : null}

            <div className="border-t border-slate-100 px-4 py-3.5">
              <label htmlFor="bill-remarks" className="mb-1 block text-[10.5px] font-extrabold uppercase tracking-[0.07em] text-slate-400">
                Remarks{' '}
                <span className="font-semibold normal-case tracking-normal">
                  {remarksRequired ? '· needed for Others · ' : '· optional · '}your approvers and Finance see this
                </span>
              </label>
              <textarea
                id="bill-remarks"
                value={remarks}
                onChange={(event) => setRemarks(event.target.value.slice(0, REMARKS_MAX))}
                maxLength={REMARKS_MAX}
                rows={2}
                disabled={isLocked}
                placeholder={
                  remarksRequired
                    ? 'What was this expense for, and where was it spent?'
                    : 'Anything they should know about this bill, like a cab shared with a colleague'
                }
                className={`w-full resize-y rounded-[9px] border bg-white px-2.5 py-2 text-[13px] text-ink outline-none transition-colors focus:border-brand disabled:cursor-not-allowed disabled:bg-slate-50 disabled:text-slate-500 ${
                  blockingKeys.has('remarks') ? 'border-rose-300' : 'border-slate-200'
                }`}
              />
              {blockingKeys.has('remarks') && !isLocked ? (
                <p className="mt-1 flex items-start gap-1.5 text-[11.5px] font-bold text-rose-700">
                  <AlertTriangle size={12} className="mt-0.5 flex-none" />
                  You picked Others, so say what this expense was for and where it was spent.
                </p>
              ) : null}
              {remarks.length > REMARKS_MAX - 100 ? (
                <div className="mt-0.5 text-right text-[11px] text-slate-400">
                  {remarks.length}/{REMARKS_MAX}
                </div>
              ) : null}
            </div>
          </section>

          <section aria-labelledby="fields-h" className="overflow-hidden rounded-[14px] border border-slate-200 bg-white">
            <div className="flex items-center justify-between gap-3 px-4 py-3">
              <div className="min-w-0">
                <h2 id="fields-h" className="text-[13.5px] font-extrabold text-ink">
                  More details <span className="font-semibold text-slate-400">· optional</span>
                </h2>
                <p className="mt-0.5 text-xs text-slate-500">Vendor, date, GSTINs and taxes as we read them. Fix anything that&apos;s wrong. None of it holds the review back.</p>
              </div>
              <button
                type="button"
                onClick={() => setMoreOpen((open) => !open)}
                aria-expanded={moreOpen}
                aria-controls="more-details"
                className="inline-flex h-8 flex-none items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 text-xs font-bold text-slate-700 hover:bg-slate-50"
              >
                {moreOpen ? 'Hide' : 'Show'}
                <ChevronDown size={14} className={`transition-transform duration-200 ${moreOpen ? 'rotate-180' : ''}`} />
              </button>
            </div>
            {moreOpen ? (
              <div id="more-details">
                {GROUPS.map((g) => {
                  const fields = invoice.fields.filter((f) => g.match(f.field_key));
                  if (!fields.length) return null;
                  return (
                    <div key={g.key}>
                      <div className="flex justify-between border-y border-slate-100 bg-slate-50 px-4 py-[7px] text-[10.5px] font-extrabold uppercase tracking-[0.07em] text-slate-400">
                        <span>{g.title}</span>
                        {g.note ? <span className="font-semibold normal-case tracking-normal">{g.note}</span> : null}
                      </div>
                      {fields.map((field, idx) => (
                        <div
                          key={field.id}
                          className={`grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 gap-y-1.5 px-4 py-[9px] ${idx ? 'border-t border-t-slate-100' : ''} sm:grid-cols-[150px_minmax(0,1fr)_minmax(140px,auto)]`}
                        >
                          <div className="min-w-0 text-[12.5px] font-bold text-slate-700">
                            {FIELD_LABELS[field.field_key] || field.field_key}
                            {FIELD_HINTS[field.field_key] ? <span className="block text-[11px] font-medium text-slate-400">{FIELD_HINTS[field.field_key]}</span> : null}
                          </div>
                          <div className="col-span-2 row-start-2 sm:col-span-1 sm:row-start-auto">{renderInput(field)}</div>
                          <div className="col-start-2 row-start-1 sm:col-start-auto sm:row-start-auto">{renderStatus(field)}</div>
                        </div>
                      ))}
                    </div>
                  );
                })}
              </div>
            ) : null}
          </section>

          {invoice.line_items.length ? (
            <section aria-labelledby="items-h" className="overflow-hidden rounded-[14px] border border-slate-200 bg-white">
              <div className="flex items-center justify-between gap-2 border-b border-slate-100 px-4 py-3">
                <h2 id="items-h" className="text-[13.5px] font-extrabold text-ink">
                  Line items
                </h2>
                <span className="text-xs text-slate-500">
                  {invoice.line_items.length} item{invoice.line_items.length > 1 ? 's' : ''} · amounts in ₹
                </span>
              </div>
              {invoice.line_items.some((item) => item.is_blacklisted) ? (
                <div className="flex gap-2 border-b border-slate-100 bg-rose-50 px-4 py-2.5 text-xs text-rose-800">
                  <AlertTriangle size={14} className="mt-px flex-none text-rose-600" />
                  <span>Alcohol or tobacco was detected in line items. This claim will be automatically flagged for compliance review.</span>
                </div>
              ) : null}
              <div className="overflow-x-auto">
                <table className="w-full border-collapse text-[12.5px]">
                  <thead>
                    <tr className="bg-slate-50 text-[10.5px] font-extrabold uppercase tracking-[0.06em] text-slate-400">
                      <th className="px-4 py-2 text-left">Item</th>
                      <th className="px-4 py-2 text-right">Qty</th>
                      <th className="px-4 py-2 text-left">Category</th>
                      <th className="px-4 py-2 text-right">Amount</th>
                    </tr>
                  </thead>
                  <tbody>
                    {invoice.line_items.map((item) => (
                      <tr key={item.id} className="border-t border-slate-100">
                        <td className="px-4 py-2.5 text-slate-700">
                          {item.description}
                          {item.is_blacklisted ? <span className="ml-1.5 rounded bg-rose-50 px-1.5 text-[10.5px] font-bold text-rose-700">Flagged</span> : null}
                        </td>
                        <td className="px-4 py-2.5 text-right font-mono">{Number(item.quantity).toFixed(0)}</td>
                        <td className="px-4 py-2.5">
                          {canPickCategory && lineItems.length > 1 ? (
                            <select
                              value={lineCategories[item.id] || ''}
                              onChange={(event) => setLineCategory(item.id, event.target.value)}
                              aria-label={`Expense category for ${item.description}`}
                              className={`h-8 w-full min-w-[150px] max-w-[240px] rounded-lg border bg-white px-1.5 text-[12px] font-semibold text-ink outline-none focus:border-brand ${
                                uncategorisedLines.includes(item) ? 'border-rose-300' : 'border-slate-200'
                              }`}
                            >
                              {!lineCategories[item.id] ? (
                                <option value="" disabled>
                                  Pick a category
                                </option>
                              ) : null}
                              {lineCategories[item.id] && !optionByName[lineCategories[item.id].toLowerCase()] ? (
                                <option value={lineCategories[item.id]} disabled>
                                  {lineCategories[item.id]} (not in the policy)
                                </option>
                              ) : null}
                              {categoryOptions.map((option) => (
                                <option key={option.name} value={option.name}>
                                  {optionLabel(option)}
                                </option>
                              ))}
                            </select>
                          ) : lineCategories[item.id] ? (
                            <span className="whitespace-nowrap rounded-md bg-slate-100 px-1.5 py-px text-[11px] font-bold text-slate-500">{lineCategories[item.id]}</span>
                          ) : (
                            <span className="text-slate-300">—</span>
                          )}
                        </td>
                        <td className="px-4 py-2.5 text-right font-mono font-semibold text-ink">
                          ₹{Number(item.total_amount).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          ) : null}

          {error ? <div className="text-xs font-semibold text-red-600">{error.message}</div> : null}

          {/* Sticky bar: what's left + save */}
          <div className="sticky bottom-4 z-20 flex items-center gap-3 rounded-[14px] bg-ink py-2.5 pl-4 pr-3 text-slate-300 shadow-[0_12px_28px_rgba(15,23,42,.25)]">
            <div className="min-w-0 flex-1 text-[12.5px]">
              <b className="block text-[13px] text-white">
                {isLocked
                  ? 'Read only'
                  : blockers.length
                    ? `${blockers.length} thing${blockers.length > 1 ? 's' : ''} left`
                    : invoice.status === 'REVIEWED'
                      ? 'Reviewed. Save again after any change'
                      : 'Everything checked'}
              </b>
              <span className="block truncate">
                {isLocked
                  ? `On ${invoice.linked_claim_reference || 'a claim'}`
                  : blockers.length
                    ? blockers.map((b) => b.text).join(' · ')
                    : embedded
                      ? 'Save it and the bill is ready for this claim.'
                      : 'You can now put this invoice on a claim.'}
              </span>
            </div>
            {isLocked && embedded ? (
              <button
                type="button"
                onClick={onClose}
                className="inline-flex h-[34px] items-center rounded-[9px] border border-slate-700 bg-slate-800 px-3 text-xs font-bold text-slate-200 hover:bg-slate-700"
              >
                Close
              </button>
            ) : isLocked ? (
              <Link to="/invoices" className="inline-flex h-[34px] items-center rounded-[9px] border border-slate-700 bg-slate-800 px-3 text-xs font-bold text-slate-200 hover:bg-slate-700">
                Back to invoices
              </Link>
            ) : (
              <button
                type="button"
                className="inline-flex h-[34px] flex-none items-center rounded-[9px] bg-white px-3.5 text-xs font-bold text-ink hover:bg-slate-100 disabled:cursor-not-allowed disabled:bg-slate-700 disabled:text-slate-400"
                disabled={saving || !canSave}
                // A failed save is shown below the form (useAsyncAction keeps the error); nothing else to do here.
                onClick={() => save().catch(() => {})}
              >
                {saving ? 'Saving…' : 'Save & finish review'}
              </button>
            )}
          </div>
        </div>
      </div>

      {showSuccessModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/60 p-4 backdrop-blur-sm">
          <div className="w-full max-w-md rounded-2xl border border-slate-100 bg-white p-6 text-center shadow-2xl">
            <div className="mx-auto mb-4 flex h-16 w-16 items-center justify-center rounded-full bg-emerald-50 text-emerald-500 ring-8 ring-emerald-50/50">
              <CheckCircle2 size={36} />
            </div>
            <h3 className="text-lg font-bold text-slate-900">Review saved</h3>
            <p className="mt-2 text-sm leading-relaxed text-slate-500">This invoice can now go on a claim. Taking you back to your invoices…</p>
            <div className="mt-6">
              <button
                type="button"
                className="inline-flex h-10 w-full items-center justify-center rounded-lg bg-brand text-sm font-bold text-white hover:bg-brand/90"
                onClick={() => navigate('/invoices')}
              >
                Back to invoices
              </button>
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
