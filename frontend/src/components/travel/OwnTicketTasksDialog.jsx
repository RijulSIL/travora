import { CalendarClock, X } from 'lucide-react';
import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';

import useBodyScrollLock from '../../hooks/useBodyScrollLock';
import { reimbursementApi } from '../../services/reimbursementApi';
import { showToast } from '../../store/toastStore';
import { TicketTasksSection } from './TicketTaskForm';
import { CANCEL, openTasks, taskFormData } from './ticketTask';
import { travelRef } from './travelRequestView';

/**
 * The traveller's own tickets an approved trip change left to cancel or rebook (they booked them
 * themselves): each with its charges, the receipt for any, and the new ticket for a rebooked leg.
 * `onChanged(request)`: after each one, with the trip as it is now; closing when none are left.
 */
export default function OwnTicketTasksDialog({ request, onClose, onChanged }) {
  useBodyScrollLock(true);
  const [current, setCurrent] = useState(request);
  const [busyId, setBusyId] = useState(null);
  const tasks = openTasks(current?.tasks, 'SELF');
  const ref = travelRef(current.id, current.reference);

  useEffect(() => {
    const onKey = (e) => {
      if (e.key === 'Escape' && !busyId) onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose, busyId]);

  async function read(task, file) {
    const fd = new FormData();
    fd.append('file', file);
    const { data } = await reimbursementApi.readOwnNewTicket(current.id, task.id, fd);
    return {
      ref: data.ref,
      filename: data.filename,
      pnr: data.read?.pnr,
      provider: data.read?.provider,
      amount: data.read?.amount,
      mismatch: data.read?.mismatch,
      error: data.read_error,
    };
  }

  async function submit(task, fields) {
    setBusyId(task.id);
    try {
      const fd = taskFormData(task, fields, { self: true });
      const { data } = task.kind === CANCEL
        ? await reimbursementApi.cancelOwnTicket(current.id, task.id, fd)
        : await reimbursementApi.rescheduleOwnTicket(current.id, task.id, fd);
      const billed = (data.invoices || []).filter((i) => i.status === 'created' || i.status === 'already_there');
      showToast(
        `${task.kind === CANCEL ? 'Ticket marked cancelled' : 'New ticket saved'}${billed.length ? ' — your bills are in Upload Invoice for your travel claim' : ''}`,
        'success',
      );
      const next = data.request || current;
      setCurrent(next);
      onChanged?.(next);
      if (!openTasks(next.tasks, 'SELF').length) onClose();
    } catch (err) {
      const detail = err?.response?.data?.detail;
      showToast(typeof detail === 'string' ? detail : 'Couldn’t save this — try again', 'error');
    } finally {
      setBusyId(null);
    }
  }

  return createPortal(
    <div className="fixed inset-0 z-[100] grid place-items-center bg-slate-900/60 p-4 backdrop-blur-sm">
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="own-ticket-tasks-title"
        className="flex max-h-[92vh] w-full max-w-[600px] flex-col overflow-hidden rounded-[18px] bg-white shadow-2xl"
      >
        <div className="flex shrink-0 items-start gap-3 border-b border-slate-100 px-4 pb-4 pt-[18px] sm:px-[22px]">
          <span className="flex h-10 w-10 flex-none items-center justify-center rounded-xl bg-amber-50 text-amber-700">
            <CalendarClock size={19} />
          </span>
          <div className="min-w-0 flex-1">
            <h2 id="own-ticket-tasks-title" className="text-[17px] font-extrabold leading-tight text-ink">
              Update your tickets · {ref}
            </h2>
            <p className="mt-1 text-[12.5px] leading-relaxed text-slate-500">
              Your change was approved. Cancel or rebook the tickets you booked yourself, and enter what it cost (0 if nothing). Attach the receipt
              for any charges so you can claim them.
            </p>
          </div>
          <button
            type="button"
            aria-label="Close"
            onClick={onClose}
            disabled={Boolean(busyId)}
            className="-mr-1.5 rounded-lg p-1.5 text-slate-400 transition-colors hover:bg-slate-100 hover:text-slate-600 disabled:opacity-50"
          >
            <X size={18} />
          </button>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto bg-slate-50/70 px-4 py-4 sm:px-[22px]">
          {tasks.length ? (
            <TicketTasksSection tasks={tasks} title="Your tickets to update" self onRead={read} onSubmit={submit} busyId={busyId} />
          ) : (
            <p className="text-sm text-slate-500">Nothing left to update on this trip.</p>
          )}
        </div>
      </div>
    </div>,
    document.body,
  );
}
