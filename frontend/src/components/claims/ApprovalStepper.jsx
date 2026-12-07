import { Check, X, ArrowLeft, Clock, Circle, ShieldAlert, SkipForward } from 'lucide-react';

import { formatDatetime } from '../../utils/formatters';

function statusMeta(status) {
  if (status === 'APPROVED') return { icon: Check, className: 'bg-emerald-50 text-emerald-600 border-emerald-200/60' };
  if (status === 'REJECTED') return { icon: X, className: 'bg-red-50 text-red-600 border-red-200/60' };
  if (status === 'SENT_BACK') return { icon: ArrowLeft, className: 'bg-amber-50 text-amber-600 border-amber-200/60' };
  if (status === 'PENDING') return { icon: Clock, className: 'bg-blue-50 text-blue-600 border-blue-200/60 animate-pulse' };
  if (status === 'AWAITING') return { icon: Circle, className: 'bg-slate-50/60 text-slate-400 border-slate-200/40' };
  // Approver didn't act within the SLA, so it passed to the next approver.
  if (status === 'SLA_SKIPPED') return { icon: SkipForward, className: 'bg-orange-50 text-orange-600 border-orange-200/60' };
  if (status === 'SKIPPED_OWN' || status === 'OVERRIDE_SKIPPED' || status === 'SKIPPED_ALREADY_APPROVED') {
    return { icon: SkipForward, className: 'bg-slate-50 text-slate-500 border-slate-200/60' };
  }
  return { icon: Circle, className: 'bg-slate-50/60 text-slate-400 border-slate-200/40' };
}

function statusText(status) {
  if (status === 'SLA_SKIPPED') return 'SLA missed — passed on';
  // Only the claimant could have approved this step, so it was passed over.
  if (status === 'SKIPPED_OWN') return "Skipped — can't approve own claim";
  if (status === 'OVERRIDE_SKIPPED') return 'Skipped by an admin override';
  if (status === 'SKIPPED_ALREADY_APPROVED') return 'Skipped — the CEO already approved it earlier';
  return status;
}

function slaText(deadlineIso) {
  if (!deadlineIso) return null;
  const now = Date.now();
  const deadline = new Date(deadlineIso).getTime();
  const diff = deadline - now;
  if (diff <= 0) return { label: 'SLA breached', className: 'text-red-600 font-bold' };
  const hrs = Math.floor(diff / (1000 * 60 * 60));
  const mins = Math.floor((diff % (1000 * 60 * 60)) / (1000 * 60));
  const klass = hrs < 24 ? 'text-amber-600 font-bold' : 'text-slate-400';
  return { label: `SLA: ${hrs}h ${mins}m remaining`, className: klass };
}

function ExceptionApprovalRow({ step }) {
  const meta = statusMeta(step.status);
  const IconComponent = step.status === 'PENDING' ? ShieldAlert : meta.icon;
  return (
    <div className="rounded-xl border border-amber-100 bg-amber-50/30 p-3.5 shadow-sm">
      <div className="flex items-center gap-2.5 text-sm font-bold text-slate-800">
        <span className={`inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-full border ${meta.className}`}>
          <IconComponent size={12} className="stroke-[3]" />
        </span>
        <span>
          Exception: {step.exception_type_label} · {step.required_role.replaceAll('_', ' ')} ·{' '}
          <span className="text-xs uppercase tracking-wider text-slate-500 font-semibold">{statusText(step.status)}</span>
        </span>
      </div>
      <div className="mt-1.5 pl-[38px] text-xs text-slate-500 font-medium">
        {step.acted_at
          ? `${step.acted_by_name ? `${step.acted_by_name} · ` : ''}${formatDatetime(step.acted_at)}`
          : step.pending_approver_names?.length
            ? `Awaiting decision from ${step.pending_approver_names.join(', ')}`
            : 'Awaiting decision'}
      </div>
      {step.comment ? (
        <div className="mt-2.5 pl-[38px]">
          <p className="rounded-lg bg-white/60 border border-slate-100/50 px-3 py-2 text-xs italic text-slate-600">
            &quot;{step.comment}&quot;
          </p>
        </div>
      ) : null}
    </div>
  );
}

function UpcomingStageRow({ stage }) {
  return (
    <div className="rounded-xl border border-dashed border-slate-200 bg-white p-3.5">
      <div className="flex items-center gap-2.5 text-sm font-semibold text-slate-400">
        <span className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-full border bg-slate-50/60 text-slate-300 border-slate-200/40">
          <Circle size={12} className="stroke-[3]" />
        </span>
        <span>
          Stage {stage.stage_number}: {stage.label} ·{' '}
          <span className="text-xs uppercase tracking-wider">Not started yet</span>
        </span>
      </div>
      <div className="mt-1.5 pl-[38px] text-xs text-slate-400">
        {stage.pending_approver_names?.length
          ? `Will go to ${stage.pending_approver_names.join(', ')} once the exception above is resolved.`
          : 'Starts once the exception above is resolved.'}
      </div>
    </div>
  );
}

export default function ApprovalStepper({ stages = [], exceptionStages = [], upcomingStages = [] }) {
  if (!stages.length && !exceptionStages.length) {
    return <p className="text-sm text-slate-500">Approval chain unavailable.</p>;
  }
  return (
    <div className="space-y-3.5">
      {exceptionStages.map((step, idx) => (
        <ExceptionApprovalRow key={`exc-${step.exception_request_id}-${idx}`} step={step} />
      ))}
      {upcomingStages.map((stage) => (
        <UpcomingStageRow key={`upcoming-${stage.stage_number}`} stage={stage} />
      ))}
      {stages.map((stage) => {
        const meta = statusMeta(stage.status);
        const IconComponent = meta.icon;
        const sla = stage.status === 'PENDING' ? slaText(stage.sla_deadline_at) : null;
        return (
          <div
            key={stage.stage_number}
            className="rounded-xl border border-slate-100 bg-slate-50/20 p-3.5 hover:bg-slate-50/50 transition-all duration-150 shadow-sm"
          >
            <div className="flex items-center gap-2.5 text-sm font-bold text-slate-800">
              <span className={`inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-full border ${meta.className}`}>
                <IconComponent size={12} className="stroke-[3]" />
              </span>
              <span>
                Stage {stage.stage_number}: {stage.label} · <span className="text-xs uppercase tracking-wider text-slate-500 font-semibold">{statusText(stage.status)}</span>
              </span>
            </div>
            <div className="mt-1.5 pl-[38px] text-xs text-slate-500 font-medium">
              {stage.decided_at
                ? `${stage.decided_by_name ? `${stage.decided_by_name} · ` : ''}${formatDatetime(stage.decided_at)}`
                : stage.pending_approver_names?.length
                  ? `${stage.status === 'PENDING' ? 'Awaiting' : 'Assigned to'}: ${stage.pending_approver_names.join(', ')}`
                  : 'Not started'}
            </div>
            {sla ? (
              <div className={`mt-1.5 pl-[38px] text-xs flex items-center gap-1.5 ${sla.className}`}>
                <Clock size={12} />
                <span>{sla.label}</span>
              </div>
            ) : null}
            {stage.comment ? (
              <div className="mt-2.5 pl-[38px]">
                <p className="rounded-lg bg-white/60 border border-slate-100/50 px-3 py-2 text-xs italic text-slate-600">
                  &quot;{stage.comment}&quot;
                </p>
              </div>
            ) : null}
          </div>
        );
      })}
    </div>
  );
}
