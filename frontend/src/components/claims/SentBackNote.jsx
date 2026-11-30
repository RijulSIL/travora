import { Undo2 } from 'lucide-react';
import { useEffect, useState } from 'react';

import { reimbursementApi } from '../../services/reimbursementApi';
import { Note } from './ClaimWizardShell';

/** Above every step of a claim form while the claim is sent back: who sent it back and what they
 * asked for, from its latest send-back on the claim's timeline (the same one the claim page shows). */
export default function SentBackNote({ claim }) {
  const claimId = claim?.status === 'SENT_BACK' ? claim.id : null;
  const [event, setEvent] = useState(null);

  useEffect(() => {
    setEvent(null);
    if (!claimId) return undefined;
    let cancelled = false;
    reimbursementApi
      .claimTimeline(claimId)
      .then((r) => {
        if (!cancelled) setEvent([...(r.data || [])].reverse().find((e) => e.event === 'sent_back') || null);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [claimId]);

  if (!claimId) return null;
  return (
    <Note tone="rose" icon={Undo2} title={event?.actor ? `Sent back by ${event.actor}` : 'Sent back to fix'}>
      {event?.comment ? <>&ldquo;{event.comment}&rdquo; </> : null}
      Make the changes asked for and submit it again.
    </Note>
  );
}
