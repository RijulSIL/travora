import { FileDown } from 'lucide-react';
import { useState } from 'react';

import { reimbursementApi } from '../../services/reimbursementApi';
import { showToast } from '../../store/toastStore';

/** Save the claim summary PDF: the expense statement & payment voucher (any policy exceptions called
 * out and marked on their rows), then every bill as uploaded, on the company letterhead
 * (GET /claims/{id}/summary-pdf). */
export async function downloadClaimSummary(claimId, reference) {
  const res = await reimbursementApi.claimSummaryPdfBlob(claimId, { suppressErrorToast: true });
  const url = URL.createObjectURL(new Blob([res.data], { type: 'application/pdf' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = `${(reference || `claim-${claimId}`).replace(/[^A-Za-z0-9._-]+/g, '-')}-summary.pdf`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

/**
 * The claim summary PDF, one click away wherever a claim is decided: the Review window, each claim
 * in Pending approvals (every step), the claim exceptions panel and Finance's payment queue.
 */
export default function ClaimSummaryButton({ claimId, reference, className, label = 'Claim summary' }) {
  const [busy, setBusy] = useState(false);
  const download = async (event) => {
    event.stopPropagation();
    setBusy(true);
    try {
      await downloadClaimSummary(claimId, reference);
    } catch {
      showToast('Couldn’t prepare the claim summary. Try again.', 'error');
    } finally {
      setBusy(false);
    }
  };
  return (
    <button
      type="button"
      className={className}
      disabled={busy}
      title="Download the claim summary: the expense statement with any policy exceptions, then the bills, in one PDF"
      onClick={download}
    >
      <FileDown size={13} /> {busy ? 'Preparing…' : label}
    </button>
  );
}
