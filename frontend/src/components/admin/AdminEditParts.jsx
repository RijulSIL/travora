import { FileText, Paperclip, PencilLine, X } from 'lucide-react';
import { useRef } from 'react';

import { adminApi } from '../../services/adminApi';
import { showToast } from '../../store/toastStore';
import { formatDate, formatDatetime } from '../../utils/formatters';

/*
 * Pieces shared by the IT admin's edit panels (TravelRequestEdit, ClaimEdit — the edit_requests
 * permission, admin_edit_service on the server) and by everyone else's view of an edited request.
 *
 * The admin writes a reason (required) and may attach a proof: an image or a PDF, up to 10 MB.
 * The reason and the proof stay with the IT admins (their edit panel and Audit Logs); everyone
 * else only sees that it was "Edited by IT Admin with permission" and which fields changed.
 */

export const REASON_MIN = 5;
export const REASON_MAX = 1000;
const PROOF_MAX_BYTES = 10 * 1024 * 1024;
const PROOF_ACCEPT = 'application/pdf,.pdf,image/jpeg,image/png,image/heic,image/heif,.heic,.heif,.jpg,.jpeg,.png';

export const apiError = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail) && detail[0]?.msg) return detail[0].msg;
  return fallback;
};

/** Opens the proof attached to an edit in a new tab. */
export async function openEditProof(editId) {
  try {
    const res = await adminApi.adminEditProof(editId);
    window.open(URL.createObjectURL(res.data), '_blank', 'noopener');
  } catch (err) {
    showToast(apiError(err, 'Could not open the proof'), 'error');
  }
}

/** The reason (required) and the optional proof, at the bottom of an edit panel. */
export function ReasonAndProof({ idPrefix, reason, onReason, proof, onProof }) {
  const inputRef = useRef(null);
  const pick = (file) => {
    if (!file) return;
    if (file.size > PROOF_MAX_BYTES) {
      showToast('The proof is larger than 10 MB', 'error');
      return;
    }
    onProof(file);
  };
  const short = reason.trim().length > 0 && reason.trim().length < REASON_MIN;
  return (
    <div className="grid gap-3 sm:grid-cols-[minmax(0,1fr)_minmax(0,0.8fr)]">
      <div>
        <label className="mb-1 block text-xs font-semibold text-slate-700" htmlFor={`${idPrefix}-reason`}>
          Reason for the change <span className="text-rose-600">*</span>
        </label>
        <textarea
          id={`${idPrefix}-reason`}
          className="field w-full"
          rows={2}
          maxLength={REASON_MAX}
          value={reason}
          onChange={(e) => onReason(e.target.value)}
          placeholder="e.g. Traveller asked by email on 07/12/2026 to move the return a day later"
          aria-invalid={short}
        />
        {short ? <p className="mt-0.5 text-[11px] font-bold text-rose-600">Say a little more about why</p> : null}
      </div>
      <div>
        <span className="mb-1 block text-xs font-semibold text-slate-700">
          Proof <span className="font-normal text-slate-500">(optional: an image or PDF, up to 10 MB)</span>
        </span>
        {proof ? (
          <div className="flex items-center gap-2 rounded-[10px] border border-slate-200 bg-white px-2.5 py-2 text-xs">
            <FileText size={14} className="shrink-0 text-slate-500" />
            <span className="min-w-0 flex-1 truncate font-semibold text-ink" title={proof.name}>
              {proof.name}
            </span>
            <button
              type="button"
              aria-label="Remove the proof"
              className="grid h-6 w-6 place-items-center rounded-md text-slate-400 hover:bg-slate-100 hover:text-rose-600"
              onClick={() => {
                onProof(null);
                if (inputRef.current) inputRef.current.value = '';
              }}
            >
              <X size={13} />
            </button>
          </div>
        ) : (
          <button
            type="button"
            className="inline-flex items-center gap-1.5 rounded-[10px] border border-dashed border-slate-300 bg-white px-3 py-2 text-xs font-bold text-slate-600 hover:border-brand hover:text-brand"
            onClick={() => inputRef.current?.click()}
          >
            <Paperclip size={13} /> Attach proof
          </button>
        )}
        <input
          ref={inputRef}
          type="file"
          className="hidden"
          accept={PROOF_ACCEPT}
          onChange={(e) => pick(e.target.files?.[0])}
          aria-label="Proof file"
        />
        <p className="mt-1 text-[11px] text-slate-500">
          The reason and the proof go on the audit log for IT admins. Others only see that it was edited with permission.
        </p>
      </div>
    </div>
  );
}

/** Earlier edits in full, for the IT admin: when, who, why, what changed, and the proof. */
export function EditHistory({ edits }) {
  if (!edits?.length) return null;
  return (
    <div className="space-y-2">
      <p className="text-[10.5px] font-extrabold uppercase tracking-[0.07em] text-slate-400">Earlier changes</p>
      {[...edits].reverse().map((edit) => (
        <div key={edit.id} className="rounded-[10px] border border-slate-200 bg-white px-3 py-2 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-slate-600">
              <b className="text-ink">{edit.edited_by}</b> · {formatDatetime(edit.edited_at)}
              {edit.switched_to_self ? <span className="ml-1.5 rounded-full bg-amber-100 px-1.5 py-0.5 text-[10.5px] font-bold text-amber-800">Switched to self booking</span> : null}
              {edit.switched_to_company ? <span className="ml-1.5 rounded-full bg-sky-100 px-1.5 py-0.5 text-[10.5px] font-bold text-sky-800">Switched to corporate booking</span> : null}
            </span>
            {edit.proof_filename ? (
              <button type="button" className="inline-flex items-center gap-1 font-bold text-brand hover:underline" onClick={() => openEditProof(edit.id)}>
                <Paperclip size={12} /> {edit.proof_filename}
              </button>
            ) : (
              <span className="text-slate-400">No proof attached</span>
            )}
          </div>
          <p className="mt-1 text-slate-700">
            <span className="font-semibold">Reason:</span> {edit.reason}
          </p>
          <ChangeList changes={edit.changes} />
        </div>
      ))}
    </div>
  );
}

/** "Label: before → after" for each change. */
export function ChangeList({ changes, className = '' }) {
  if (!changes?.length) return null;
  return (
    <ul className={`mt-1 space-y-0.5 text-slate-600 ${className}`}>
      {changes.map((c, i) => (
        <li key={`${c.label}-${i}`} className="break-words">
          <span className="font-semibold text-slate-700">{c.label}:</span>{' '}
          <span className="text-slate-500 line-through decoration-slate-300">{c.before ?? '—'}</span>
          {' → '}
          <span className="font-semibold text-ink">{c.after ?? '—'}</span>
        </li>
      ))}
    </ul>
  );
}

/**
 * What everyone else sees about IT admin edits of a request or claim (its `admin_edits`): when,
 * that it was done by IT Admin with permission, and which fields changed — never the reason.
 */
export function EditedByAdminNote({ edits, className = '' }) {
  if (!edits?.length) return null;
  return (
    <div className={`rounded-[10px] border border-indigo-200 bg-indigo-50/70 px-3 py-2 text-xs text-indigo-950 ${className}`}>
      {edits.map((edit, i) => (
        <p key={`${edit.edited_at}-${i}`} className="flex items-start gap-1.5">
          <PencilLine size={13} className="mt-px shrink-0 text-indigo-600" />
          <span>
            <b>Edited by {edit.edited_by || 'IT Admin'} with permission</b> on {formatDate(edit.edited_at)}
            {edit.switched_to_self ? ' · changed to self booking' : ''}
            {edit.switched_to_company ? ' · changed to corporate booking' : ''}
            {edit.changed_fields?.length ? <span className="text-indigo-900/80"> · changed: {edit.changed_fields.join(', ')}</span> : null}
          </span>
        </p>
      ))}
    </div>
  );
}
