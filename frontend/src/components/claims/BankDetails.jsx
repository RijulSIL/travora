import { Check, Copy, Eye, EyeOff, Landmark, Upload } from 'lucide-react';
import { useEffect, useState } from 'react';

import { BTN_GHOST, BTN_MAIN, FIELD, LABEL } from '../policy/PolicyAdminParts';
import { reimbursementApi } from '../../services/reimbursementApi';
import { showToast } from '../../store/toastStore';
import { formatDate } from '../../utils/formatters';
import { bankFormErrors, bankFromIfsc, bankPayload, cleanIfsc, formFromSaved, maskAccount } from './bankAccount';

const errorText = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  return typeof detail === 'string' ? detail : fallback;
};

const openBlob = async (load, what) => {
  try {
    const res = await load();
    window.open(URL.createObjectURL(res.data), '_blank', 'noopener');
  } catch {
    showToast(`Could not open the ${what}`, 'error');
  }
};

function FieldError({ children }) {
  return children ? <p className="mt-1 text-[11.5px] font-semibold text-rose-700">{children}</p> : null;
}

function Row({ label, children }) {
  return (
    <div className="flex items-center justify-between gap-3 py-2 text-[13px]">
      <dt className="shrink-0 text-slate-500">{label}</dt>
      <dd className="flex min-w-0 items-center justify-end gap-2 text-right font-bold text-ink">{children}</dd>
    </div>
  );
}

function CopyButton({ value, what }) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      showToast(`Could not copy the ${what}`, 'error');
    }
  };
  return (
    <button type="button" onClick={copy} title={`Copy the ${what}`} aria-label={`Copy the ${what}`} className="rounded p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700">
      {copied ? <Check size={13} className="text-emerald-600" /> : <Copy size={13} />}
    </button>
  );
}

/** The form: account holder, bank, account number (twice, unless it's the saved one), IFSC, and the
 * cancelled cheque / passbook copy (uploaded as soon as it's picked). */
function BankForm({ saved, banks, onSaved, onCancel }) {
  const [form, setForm] = useState(() => formFromSaved(saved));
  const [showErrors, setShowErrors] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState('');
  // The bank's name follows the IFSC until it's typed in by hand.
  const [bankTyped, setBankTyped] = useState(Boolean(saved?.bank_name));
  const errors = bankFormErrors(form, { savedAccount: saved?.account_number });
  const accountChanged = !saved || form.account_number.replace(/[\s-]/g, '') !== saved.account_number;
  const err = (key) => (showErrors ? errors[key] : null);

  const set = (patch) => setForm((prev) => ({ ...prev, ...patch }));
  const setIfsc = (value) => {
    const ifsc = cleanIfsc(value).slice(0, 11);
    const named = bankFromIfsc(ifsc, banks);
    set(bankTyped || !named ? { ifsc } : { ifsc, bank_name: named });
  };

  const pickFile = () => {
    const input = document.createElement('input');
    input.type = 'file';
    // Extensions and types both (some phone pickers only offer matching types); the server checks
    // what the file really is, whatever it's called.
    input.accept = '.pdf,.png,.jpg,.jpeg,.heic,application/pdf,image/png,image/jpeg,image/heic';
    input.onchange = async () => {
      const file = input.files?.[0];
      if (!file) return;
      if (file.size > 10 * 1024 * 1024) {
        showToast('The cheque or passbook copy can be up to 10 MB', 'error');
        return;
      }
      const fd = new FormData();
      fd.append('file', file);
      setUploading(true);
      try {
        const res = await reimbursementApi.uploadMyBankProof(fd);
        set({ proof_ref: res.data.ref, proof_filename: res.data.filename });
      } catch (e) {
        showToast(errorText(e, 'Could not upload the copy'), 'error');
      } finally {
        setUploading(false);
      }
    };
    input.click();
  };

  const save = async (event) => {
    event.preventDefault();
    if (Object.keys(errors).length || uploading) {
      setShowErrors(true);
      return;
    }
    setSaving(true);
    setProblem('');
    try {
      const res = await reimbursementApi.saveMyBankDetails(bankPayload(form));
      onSaved(res.data);
      showToast('Bank details saved', 'success');
    } catch (e) {
      setProblem(errorText(e, 'Could not save your bank details'));
    } finally {
      setSaving(false);
    }
  };

  return (
    <form className="space-y-3" onSubmit={save} noValidate>
      {problem ? (
        <p role="alert" className="rounded-lg bg-rose-50 px-3 py-2 text-xs font-semibold text-rose-700">
          {problem}
        </p>
      ) : null}
      <div className="grid gap-3 sm:grid-cols-2">
        <div>
          <label htmlFor="bank-holder" className={LABEL}>
            Account holder&apos;s name
          </label>
          <input id="bank-holder" className={FIELD} maxLength={100} autoComplete="name" placeholder="As the bank has it" value={form.account_holder_name} onChange={(e) => set({ account_holder_name: e.target.value })} aria-invalid={Boolean(err('account_holder_name'))} />
          <FieldError>{err('account_holder_name')}</FieldError>
        </div>
        <div>
          <label htmlFor="bank-ifsc" className={LABEL}>
            IFSC
          </label>
          <input id="bank-ifsc" className={`${FIELD} font-mono uppercase`} maxLength={11} placeholder="e.g. HDFC0001234" value={form.ifsc} onChange={(e) => setIfsc(e.target.value)} aria-invalid={Boolean(err('ifsc'))} aria-describedby="bank-ifsc-note" />
          {err('ifsc') ? <FieldError>{err('ifsc')}</FieldError> : <p id="bank-ifsc-note" className="mt-1 text-[11.5px] text-slate-500">Printed on the cheque and the passbook.</p>}
        </div>
        <div className="sm:col-span-2">
          <label htmlFor="bank-name" className={LABEL}>
            Bank
          </label>
          <input
            id="bank-name"
            className={FIELD}
            maxLength={100}
            placeholder="e.g. HDFC Bank"
            value={form.bank_name}
            onChange={(e) => {
              setBankTyped(true);
              set({ bank_name: e.target.value });
            }}
            aria-invalid={Boolean(err('bank_name'))}
          />
          <FieldError>{err('bank_name')}</FieldError>
        </div>
        <div>
          <label htmlFor="bank-account" className={LABEL}>
            Account number
          </label>
          <input id="bank-account" className={`${FIELD} font-mono`} inputMode="numeric" autoComplete="off" maxLength={24} value={form.account_number} onChange={(e) => set({ account_number: e.target.value })} aria-invalid={Boolean(err('account_number'))} />
          <FieldError>{err('account_number')}</FieldError>
        </div>
        {accountChanged ? (
          <div>
            <label htmlFor="bank-account-again" className={LABEL}>
              Account number again
            </label>
            <input
              id="bank-account-again"
              className={`${FIELD} font-mono`}
              inputMode="numeric"
              autoComplete="off"
              maxLength={24}
              value={form.account_number_again}
              onChange={(e) => set({ account_number_again: e.target.value })}
              onPaste={(e) => e.preventDefault()}
              aria-invalid={Boolean(err('account_number_again'))}
            />
            <FieldError>{err('account_number_again')}</FieldError>
          </div>
        ) : null}
      </div>
      <div>
        <span className={LABEL}>Cancelled cheque or passbook</span>
        <button
          type="button"
          onClick={pickFile}
          disabled={uploading}
          className={`w-full rounded-[10px] border-2 px-3 py-3 text-center text-xs font-semibold transition-colors ${
            form.proof_ref
              ? 'border-solid border-emerald-200 bg-emerald-50 text-emerald-800'
              : err('proof_ref')
                ? 'border-dashed border-rose-300 bg-rose-50/40 text-rose-700'
                : 'border-dashed border-slate-200 bg-slate-50/60 text-slate-500 hover:border-brand/40'
          }`}
        >
          {uploading ? (
            'Uploading…'
          ) : form.proof_ref ? (
            <span className="inline-flex items-center gap-1.5">
              <Check size={14} /> {form.proof_filename || 'Copy attached'} · Replace
            </span>
          ) : (
            <span className="inline-flex items-center gap-1.5">
              <Upload size={14} /> Upload a cancelled cheque or the passbook&apos;s front page · PDF, JPG, PNG or HEIC, up to 10 MB
            </span>
          )}
        </button>
        <FieldError>{err('proof_ref')}</FieldError>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <button type="submit" className={BTN_MAIN} disabled={saving || uploading}>
          {saving ? 'Saving…' : 'Save bank details'}
        </button>
        {onCancel ? (
          <button type="button" className={BTN_GHOST} disabled={saving} onClick={onCancel}>
            Cancel
          </button>
        ) : null}
      </div>
    </form>
  );
}

/**
 * The signed-in employee's bank account for their claims' payments: shown once saved (with Change),
 * or the form when there's none (`openWhenMissing`) or they're changing it. Every claim needs it to
 * be submitted; it's saved for their next claims. `onReadyChange(true)` once saved and not being
 * changed — what the Submit step waits for.
 */
export default function MyBankDetails({ onReadyChange, openWhenMissing = true }) {
  const [state, setState] = useState({ loading: true, details: null, canSave: true, banks: {} });
  const [editing, setEditing] = useState(false);
  const [showNumber, setShowNumber] = useState(false);
  const [loadError, setLoadError] = useState('');

  useEffect(() => {
    let live = true;
    reimbursementApi
      .myBankDetails()
      .then((res) => {
        if (!live) return;
        setState({ loading: false, details: res.data?.details || null, canSave: res.data?.can_save !== false, banks: res.data?.banks_by_ifsc || {} });
      })
      .catch((e) => live && (setLoadError(errorText(e, 'Could not load your bank details')), setState((s) => ({ ...s, loading: false }))));
    return () => {
      live = false;
    };
  }, []);

  const { loading, details, canSave, banks } = state;
  const formOpen = editing || (!details && openWhenMissing && canSave && !loading);
  const ready = Boolean(details) && !formOpen;
  useEffect(() => {
    onReadyChange?.(ready);
  }, [ready, onReadyChange]);

  if (loading) return <div className="h-16 animate-pulse rounded-xl bg-slate-100" aria-label="Loading your bank details" />;
  if (loadError) return <p className="rounded-lg bg-rose-50 px-3 py-2 text-xs font-semibold text-rose-700">{loadError}</p>;
  if (!canSave) {
    return (
      <p className="rounded-lg bg-amber-50 px-3 py-2 text-xs font-semibold text-amber-800">
        Your account isn&apos;t linked to an employee record, so bank details can&apos;t be saved. Ask IT Admin to link it.
      </p>
    );
  }
  if (formOpen) {
    return (
      <BankForm
        saved={details}
        banks={banks}
        onCancel={details ? () => setEditing(false) : null}
        onSaved={(data) => {
          setState((s) => ({ ...s, details: data?.details || null, banks: data?.banks_by_ifsc || s.banks }));
          setEditing(false);
        }}
      />
    );
  }
  if (!details) {
    return (
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="rounded-lg bg-amber-50 px-3 py-2 text-xs font-semibold text-amber-800">Not added yet. You&apos;ll need them to submit a claim.</p>
        <button type="button" className={BTN_MAIN} onClick={() => setEditing(true)}>
          Add bank details
        </button>
      </div>
    );
  }
  return (
    <div>
      <dl className="flex flex-col divide-y divide-slate-100">
        <Row label="Account holder">
          <span className="break-words">{details.account_holder_name}</span>
        </Row>
        <Row label="Bank">
          <span className="break-words">
            {details.bank_name} <span className="font-mono text-xs font-semibold text-slate-500">· {details.ifsc}</span>
          </span>
        </Row>
        <Row label="Account number">
          <span className="font-mono">{showNumber ? details.account_number : details.account_number_masked || maskAccount(details.account_number)}</span>
          <button type="button" onClick={() => setShowNumber((v) => !v)} className="rounded p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700" aria-label={showNumber ? 'Hide the account number' : 'Show the account number'}>
            {showNumber ? <EyeOff size={13} /> : <Eye size={13} />}
          </button>
        </Row>
        <Row label="Cheque / passbook">
          <span className="min-w-0 truncate text-xs font-semibold text-slate-500">{details.proof_filename}</span>
          <button type="button" className={BTN_GHOST} onClick={() => openBlob(reimbursementApi.myBankProofBlob, 'copy')}>
            View
          </button>
        </Row>
      </dl>
      <div className="mt-2 flex flex-wrap items-center justify-between gap-2">
        <p className="text-[11.5px] text-slate-500">
          Saved{details.saved_at ? ` on ${formatDate(details.saved_at)}` : ''}. Claims not yet paid are paid into this account.
        </p>
        <button type="button" className={BTN_GHOST} onClick={() => setEditing(true)}>
          Change
        </button>
      </div>
    </div>
  );
}

/**
 * The account a claim is paid to, for whoever has the claim open: Finance and the employee see it
 * in full (with the cheque / passbook copy and copy buttons for paying); approvers and IT Admin see
 * only the bank and the last 4 digits.
 */
/**
 * The cancelled cheque / passbook copy shown in place (Finance's Pay window), so the account can be
 * checked against it before paying: a photo or PDF inline; anything a browser can't show (an iPhone
 * HEIC photo) as a button that opens it.
 */
function ProofPreview({ claimId }) {
  const [state, setState] = useState({ loading: true, url: null, type: '', missing: false, error: false });

  useEffect(() => {
    let live = true;
    let url = null;
    reimbursementApi
      .claimBankProofBlob(claimId)
      .then((res) => {
        url = URL.createObjectURL(res.data);
        if (live) setState({ loading: false, url, type: res.data?.type || '', missing: false, error: false });
      })
      .catch((err) => live && setState({ loading: false, url: null, type: '', missing: err?.response?.status === 404, error: true }));
    return () => {
      live = false;
      if (url) URL.revokeObjectURL(url);
    };
  }, [claimId]);

  const { loading, url, type, missing, error } = state;
  if (loading) return <div className="mt-2 h-40 animate-pulse rounded-lg bg-slate-100" />;
  if (error) {
    return (
      <p className="mt-2 text-xs font-semibold text-amber-800">
        {missing ? 'No cheque or passbook copy is saved for this claim.' : 'Couldn’t load the cheque or passbook copy.'}
      </p>
    );
  }
  const image = type.startsWith('image/') && !/hei[cf]/i.test(type);
  const pdf = type === 'application/pdf';
  return (
    <div className="mt-2">
      <div className="mb-1 flex items-center justify-between gap-2">
        <span className="text-[11px] font-bold uppercase tracking-[0.05em] text-slate-500">Cancelled cheque / passbook</span>
        <button type="button" className={BTN_GHOST} onClick={() => window.open(url, '_blank', 'noopener')}>
          Open
        </button>
      </div>
      {image ? <img src={url} alt="Cancelled cheque or passbook copy" className="max-h-72 w-full rounded-lg border border-slate-200 bg-white object-contain" /> : null}
      {pdf ? <iframe src={url} title="Cancelled cheque or passbook copy" className="h-72 w-full rounded-lg border border-slate-200 bg-white" /> : null}
      {!image && !pdf ? <p className="text-xs text-slate-500">This copy can’t be shown here: use Open.</p> : null}
    </div>
  );
}

/**
 * The account a claim is paid into: in full (with the cheque / passbook copy) for Finance only,
 * the bank and XXXX + last 4 digits for anyone else. `showProof`: the copy shown in place (the Pay
 * window) instead of behind a View button.
 */
export function ClaimBankAccount({ claimId, compact = false, showProof = false }) {
  const [state, setState] = useState({ loading: true, details: null, full: false, paid: false, error: false });

  useEffect(() => {
    let live = true;
    reimbursementApi
      .claimBankDetails(claimId)
      .then((res) => live && setState({ loading: false, error: false, details: res.data?.details || null, full: Boolean(res.data?.full), paid: Boolean(res.data?.paid) }))
      .catch(() => live && setState((s) => ({ ...s, loading: false, error: true })));
    return () => {
      live = false;
    };
  }, [claimId]);

  const { loading, details, full, paid, error } = state;
  const box = compact ? 'rounded-xl border border-slate-200 bg-slate-50 px-3 py-2' : 'rounded-[14px] border border-slate-200 bg-white px-4 py-3';
  const title = paid ? 'Paid into' : 'To be paid into';

  if (loading) return <div className="h-12 animate-pulse rounded-xl bg-slate-100" />;
  if (error) return null;
  if (!details) {
    return (
      <div className={`${box} text-xs`}>
        <div className="mb-0.5 flex items-center gap-1.5 font-bold text-slate-700">
          <Landmark size={13} className="text-slate-400" /> {title}
        </div>
        <p className="font-semibold text-amber-800">
          {paid ? 'No bank details were saved when this claim was paid.' : 'No bank details given yet: this claim was submitted before Travora asked for them. Check the account with the employee before paying.'}
        </p>
      </div>
    );
  }
  if (!full) {
    return (
      <div className={`${box} flex flex-wrap items-center justify-between gap-2 text-xs`}>
        <span className="flex items-center gap-1.5 font-bold text-slate-700">
          <Landmark size={13} className="text-slate-400" /> {title}
        </span>
        <span className="font-semibold text-ink">
          {details.bank_name} · <span className="font-mono">{details.account_number_masked}</span>
        </span>
      </div>
    );
  }
  return (
    <div className={box}>
      <div className="flex items-center gap-1.5 text-xs font-bold text-slate-700">
        <Landmark size={13} className="text-slate-400" /> {title}
      </div>
      <dl className="flex flex-col divide-y divide-slate-100">
        <Row label="Account holder">
          <span className="break-words">{details.account_holder_name}</span>
        </Row>
        <Row label="Bank">
          <span className="break-words">{details.bank_name}</span>
        </Row>
        <Row label="Account number">
          <span className="font-mono">{details.account_number}</span>
          <CopyButton value={details.account_number} what="account number" />
        </Row>
        <Row label="IFSC">
          <span className="font-mono">{details.ifsc}</span>
          <CopyButton value={details.ifsc} what="IFSC" />
        </Row>
        {showProof ? null : (
          <Row label="Cheque / passbook">
            <button type="button" className={BTN_GHOST} onClick={() => openBlob(() => reimbursementApi.claimBankProofBlob(claimId), 'copy')}>
              View
            </button>
          </Row>
        )}
      </dl>
      {showProof ? <ProofPreview claimId={claimId} /> : null}
    </div>
  );
}
