import { useState } from 'react';

import { reimbursementApi } from '../../services/reimbursementApi';
import { showToast } from '../../store/toastStore';

/*
 * Uploading bills from a claim form: several at once, one after another (the server reads
 * each bill as it arrives, so they can't overlap usefully). The server decides what a file is from
 * its contents (reimbursement_service._validate_upload: PDF, JPG, PNG or HEIC, up to 10 MB), not
 * from its name or the type the browser reports, so a phone photo with no extension, or an iPhone
 * photo Windows reports no type for, goes through. Only empty and too-big files are stopped here,
 * before they're sent.
 */

export const BILL_ACCEPT = '.pdf,.jpg,.jpeg,.png,.heic,.heif,application/pdf,image/jpeg,image/png,image/heic,image/heif';
const MAX_BYTES = 10 * 1024 * 1024;

/** Why a file can't be uploaded, or null when it can (whether it's a bill, the server says). */
function fileProblem(file) {
  if (!file.size) return 'the file is empty';
  if (file.size > MAX_BYTES) return 'it’s over 10 MB. Try a smaller scan or photo';
  return null;
}

/** Why an upload failed, in words: the server's own reason for a refusal, else a retry hint. */
function failureReason(err) {
  const code = err?.response?.status;
  const detail = err?.response?.data?.detail;
  if (code && code < 500 && typeof detail === 'string') return detail;
  if (!err?.response) return 'check your connection and try again';
  return 'something went wrong on our side. Try again';
}

/**
 * { uploading, uploadBills }. `uploading` is { name, pct, index, count } while bills go up
 * (pct null/100 once the server is reading the bill). Each bill is handed to `onUploaded` as soon
 * as it's in; `uploadBills(files)` resolves to all the bills that made it.
 */
export default function useBillUploads({ category, onUploaded }) {
  const [uploading, setUploading] = useState(null);

  const uploadBills = async (fileList) => {
    const files = [];
    for (const file of Array.from(fileList || [])) {
      const problem = fileProblem(file);
      if (problem) showToast(`${file.name}: ${problem}`, 'error');
      else files.push(file);
    }
    const uploaded = [];
    for (let i = 0; i < files.length; i += 1) {
      const file = files[i];
      setUploading({ name: file.name, pct: 0, index: i, count: files.length });
      const formData = new FormData();
      formData.append('file', file);
      formData.append('reimbursement_category', category);
      try {
        const response = await reimbursementApi.uploadInvoice(formData, {
          onUploadProgress: (e) => setUploading((u) => (u ? { ...u, pct: e.total ? Math.round((e.loaded * 100) / e.total) : null } : u)),
        });
        uploaded.push(response.data);
        onUploaded?.(response.data);
      } catch (err) {
        showToast(`${file.name} couldn’t be uploaded: ${failureReason(err)}`, 'error');
      }
    }
    setUploading(null);
    if (uploaded.length) showToast(uploaded.length === 1 ? 'Bill uploaded' : `${uploaded.length} bills uploaded`, 'success');
    return uploaded;
  };

  return { uploading, uploadBills };
}
