import { Fragment, useEffect, useMemo, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import {
  Search, FileText, CheckCircle2,
  ArrowRight, UploadCloud, Send,
  Clock, AlertCircle, Paperclip, ChevronDown, ChevronUp, Ban, Eye, Ticket, Trash2
} from 'lucide-react';

import SegmentUploadForm, { EMPTY_UPLOAD_FIELDS, ModeIcon } from '../../components/travel/SegmentUploadForm';
import RequestTickets, { CARD_EYEBROW } from '../../components/travel/RequestTickets';
import { companySegments, isMixed, segmentBooker } from '../../components/travel/legBooking';
import { awaitingSelfTickets } from '../../components/travel/selfTickets';
import { alsoFromRead, alsoSeqs, appendAlsoLegs, fareProblem, sameTicketPeers } from '../../components/travel/sharedTicket';
import TravellerId from '../../components/travel/TravellerId';
import TripChangeHistory from '../../components/travel/TripChangeHistory';
import { TicketTasksSection } from '../../components/travel/TicketTaskForm';
import { CANCEL, openTasks, taskFormData, whoDoes } from '../../components/travel/ticketTask';
import { EditedByAdminNote } from '../../components/admin/AdminEditParts';
import { deskCanCancel, isCancelledBooking } from '../../components/travel/travelRequestView';
import ConfirmDialog from '../../components/ui/ConfirmDialog';
import DateInput from '../../components/ui/DateInput';
import TicketPreviewDrawer from '../../components/ui/TicketPreviewDrawer';
import { useSetPageTitle } from '../../context/PageTitleContext';
import useToast from '../../hooks/useToast';
import { reimbursementApi } from '../../services/reimbursementApi';
import { formatDate, formatDatetime } from '../../utils/formatters';

const SUPPORTING_DOC_STATUSES = ['APPROVED', 'PARTIALLY_BOOKED', 'BOOKED'];

/** Optional extra documents the Travel Desk attaches to a request (hotel voucher, itinerary, ...).
 * The traveler can download them; they don't change the request's status. One added by mistake can
 * be removed (while documents can still be added) and the right one uploaded instead. */
function AdditionalDocumentsSection({ request, onUploaded, onViewDocument }) {
  const { showToast } = useToast();
  const documents = request.supporting_documents || [];
  const canUpload = SUPPORTING_DOC_STATUSES.includes(request.status);
  const [file, setFile] = useState(null);
  const [description, setDescription] = useState('');
  const [busy, setBusy] = useState(false);
  // Bumped after each upload to remount the file input — React can't clear a file input's value.
  const [inputKey, setInputKey] = useState(0);
  const inputId = `additional-doc-${request.id}`;
  const [removing, setRemoving] = useState(null);
  const [removeBusy, setRemoveBusy] = useState(false);

  async function confirmRemove() {
    if (!removing) return;
    setRemoveBusy(true);
    try {
      await reimbursementApi.travelRemoveSupportingDocument(removing.id);
      showToast('Document removed. You can upload the right one now.', 'success');
      setRemoving(null);
      await onUploaded();
    } catch (err) {
      const d = err.response?.data?.detail;
      showToast(typeof d === 'string' ? d : 'Could not remove the document', 'error');
    } finally {
      setRemoveBusy(false);
    }
  }

  async function onSubmit(e) {
    e.preventDefault();
    if (!file) {
      showToast('Choose a document to upload', 'error');
      return;
    }
    const fd = new FormData();
    fd.append('file', file);
    fd.append('description', description);
    setBusy(true);
    try {
      await reimbursementApi.travelUploadSupportingDocument(request.id, fd);
      showToast('Document added; employee notified', 'success');
      setFile(null);
      setDescription('');
      setInputKey((k) => k + 1);
      await onUploaded();
    } catch (err) {
      const d = err.response?.data?.detail;
      showToast(typeof d === 'string' ? d : 'Upload failed', 'error');
    } finally {
      setBusy(false);
    }
  }

  if (!canUpload && !documents.length) return null;
  return (
    <section className="rounded-xl border border-slate-200 bg-white p-4">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className={CARD_EYEBROW}>Additional documents</h3>
        <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[10.5px] font-bold text-slate-500">Optional</span>
      </div>
      <p className="mt-1 text-[11.5px] leading-relaxed text-slate-500">
        A hotel voucher, an itinerary or anything else for this trip. The traveller can download them; they don&apos;t change the request&apos;s status.
      </p>

      {documents.length ? (
        <ul className="mt-3 space-y-2">
          {documents.map((doc) => (
            <li key={doc.id} className="flex items-center gap-3 rounded-[10px] border border-slate-100 bg-slate-50/70 px-3 py-2">
              <span className="flex h-8 w-8 flex-none items-center justify-center rounded-lg border border-slate-200 bg-white text-slate-500">
                <Paperclip size={14} />
              </span>
              <span className="min-w-0 flex-1">
                <b className="block truncate text-[12.5px] text-ink" title={doc.description || doc.original_filename}>
                  {doc.description || doc.original_filename}
                </b>
                {doc.description ? <span className="block truncate text-[11.5px] text-slate-500">{doc.original_filename}</span> : null}
              </span>
              <button
                type="button"
                onClick={() => onViewDocument(doc)}
                aria-label={`View ${doc.description || doc.original_filename}`}
                className="inline-flex h-8 shrink-0 items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 text-[12px] font-bold text-ink hover:bg-slate-50"
              >
                <Eye size={14} /> <span className="hidden sm:inline">View</span>
              </button>
              {canUpload ? (
                <button
                  type="button"
                  onClick={() => setRemoving(doc)}
                  aria-label={`Remove ${doc.description || doc.original_filename}`}
                  title="Remove this document"
                  className="inline-flex h-8 shrink-0 items-center gap-1.5 rounded-lg border border-rose-200 bg-white px-3 text-[12px] font-bold text-rose-700 hover:bg-rose-50"
                >
                  <Trash2 size={14} /> <span className="hidden sm:inline">Remove</span>
                </button>
              ) : null}
            </li>
          ))}
        </ul>
      ) : null}

      {canUpload ? (
        <form className="mt-3 space-y-2" onSubmit={onSubmit}>
          <input
            key={inputKey}
            id={inputId}
            type="file"
            accept=".pdf,.png,.jpg,.jpeg,.heic"
            className="sr-only"
            onChange={(e) => setFile(e.target.files?.[0] || null)}
          />
          <label
            htmlFor={inputId}
            className={`flex cursor-pointer items-center gap-3 rounded-[10px] border px-3 py-2.5 transition-colors ${
              file ? 'border-slate-200 bg-slate-50/70' : 'border-dashed border-slate-300 bg-white hover:border-brand/50 hover:bg-brand/[0.03]'
            }`}
          >
            <span className={`flex h-8 w-8 flex-none items-center justify-center rounded-lg ${file ? 'border border-slate-200 bg-white text-slate-500' : 'bg-brand/10 text-brand'}`}>
              {file ? <FileText size={15} /> : <UploadCloud size={15} />}
            </span>
            <span className="min-w-0 flex-1">
              <b className="block truncate text-[12.5px] text-ink">{file ? file.name : 'Choose a document'}</b>
              <span className="block text-[11.5px] text-slate-500">{file ? 'Click to choose a different file' : 'PDF, JPG, PNG or HEIC'}</span>
            </span>
          </label>
          <div className="flex gap-2">
            <input
              className="h-9 min-w-0 flex-1 rounded-lg border border-slate-200 bg-white px-3 text-[12.5px] text-ink outline-none transition-colors focus:border-brand focus:ring-2 focus:ring-brand/15"
              placeholder="What is it? e.g. Hotel voucher"
              aria-label="Document description"
              maxLength={255}
              value={description}
              onChange={(e) => setDescription(e.target.value)}
            />
            <button
              type="submit"
              className="inline-flex h-9 shrink-0 items-center gap-1.5 rounded-lg bg-brand px-3.5 text-[12px] font-bold text-white transition-colors hover:bg-brand/90 disabled:cursor-not-allowed disabled:bg-slate-200 disabled:text-slate-500"
              disabled={busy || !file}
            >
              <UploadCloud size={14} /> {busy ? 'Uploading…' : 'Upload'}
            </button>
          </div>
        </form>
      ) : null}
      <ConfirmDialog
        open={Boolean(removing)}
        title="Remove this document?"
        description={`“${removing?.description || removing?.original_filename || 'This document'}” will be removed from the trip, and the traveller won't be able to download it any more. They're told in Travora (no email). You can then upload the right one.`}
        confirmLabel={removeBusy ? 'Removing…' : 'Remove'}
        busy={removeBusy}
        onCancel={() => (removeBusy ? null : setRemoving(null))}
        onConfirm={confirmRemove}
      />
    </section>
  );
}

const QUEUE_PAGE_SIZE = 10;

const IMPACT_LEVELS = ['L1', 'L2', 'L3A', 'L3B', 'L4A', 'L4B', 'L4C', 'L5A', 'L5B', 'L6A', 'L6B', 'L6C', 'L6D'];

function primaryTravelDate(request) {
  if (request.trip_type === 'MULTI_CITY' && request.legs?.length) {
    const dates = request.legs.map((leg) => leg.travel_date).filter(Boolean).sort();
    return dates[0] || null;
  }
  return request.travel_date || null;
}

const SORT_OPTIONS = [
  { value: '', label: 'Default order' },
  { value: 'date_asc', label: 'Travel Date (Oldest first)' },
  { value: 'date_desc', label: 'Travel Date (Newest first)' },
  { value: 'impact_asc', label: 'Impact Level (Low to High)' },
  { value: 'impact_desc', label: 'Impact Level (High to Low)' },
];

function sortRows(rows, sortBy) {
  if (!sortBy) return rows;
  const sorted = [...rows];
  sorted.sort((a, b) => {
    if (sortBy === 'date_asc' || sortBy === 'date_desc') {
      const da = primaryTravelDate(a.request) || '';
      const db = primaryTravelDate(b.request) || '';
      if (da === db) return 0;
      const cmp = da < db ? -1 : 1;
      return sortBy === 'date_asc' ? cmp : -cmp;
    }
    const ia = IMPACT_LEVELS.indexOf(a.impact_level_code);
    const ib = IMPACT_LEVELS.indexOf(b.impact_level_code);
    const na = ia === -1 ? IMPACT_LEVELS.length : ia;
    const nb = ib === -1 ? IMPACT_LEVELS.length : ib;
    return sortBy === 'impact_asc' ? na - nb : nb - na;
  });
  return sorted;
}

function getStatusDetails(status, request = null) {
  // Only the employee's tickets are outstanding: all-self trips, or mixed ones whose company legs are booked.
  if (awaitingSelfTickets(request) && companySegments(request).every((s) => s.ticket)) {
    return { label: 'Approved - Awaiting Employee’s Tickets', bg: 'bg-sky-100 text-sky-800' };
  }
  switch (status) {
    case 'BOOKED':
      return { label: 'Booked', bg: 'bg-emerald-100 text-emerald-800' };
    case 'PARTIALLY_BOOKED':
      return { label: 'Partially Booked', bg: 'bg-sky-100 text-sky-800' };
    case 'APPROVED':
      return { label: 'Approved - Awaiting Ticketing', bg: 'bg-brand/10 text-brand' };
    case 'PENDING':
      return { label: 'Pending Manager Approval', bg: 'bg-amber-100 text-amber-800' };
    case 'PENDING_EXCEPTION':
      return { label: 'Under Review (Exception)', bg: 'bg-orange-100 text-orange-800' };
    case 'REJECTED':
      return { label: 'Rejected', bg: 'bg-rose-100 text-rose-800' };
    case 'CANCELLED':
      return { label: 'Cancelled', bg: 'bg-slate-100 text-slate-500' };
    default:
      return { label: status, bg: 'bg-slate-100 text-slate-600' };
  }
}

/** The "With agent" pill: shown while a link has been sent and the request is still waiting on
 * ticketing — it disappears once every leg is booked (or the request is cancelled/rejected),
 * matching when the "Send to agent" button itself stops being offered. */
function withAgentPillVisible(request) {
  return Boolean(request.sent_to_agent) && (request.status === 'APPROVED' || request.status === 'PARTIALLY_BOOKED');
}

/** The travel agents (Admin → Company Profile): the flight agent books flight legs, the train
 * agent train legs. Bus legs have no agent — they're booked here. */
const AGENTS = {
  FLIGHT: { key: 'flight', name: 'flight agent' },
  TRAIN: { key: 'train', name: 'train agent' },
};

/** The agents a request's company-booked legs go to, in order (a mode appears once however many
 * legs it has). A leg the employee books themselves goes to nobody. */
function agentModesOf(request) {
  const modes = companySegments(request).map((s) => String(s.mode || request.travel_mode || '').toUpperCase());
  return Object.keys(AGENTS).filter((mode) => modes.includes(mode));
}

/** How many of a request's company-booked legs no agent books (buses): the Travel Desk books them. */
function deskLegCount(request) {
  return companySegments(request).filter((s) => !AGENTS[String(s.mode || request.travel_mode || '').toUpperCase()]).length;
}

export default function TravelDeskPage() {
  useSetPageTitle('Travel Desk');
  const { showToast } = useToast();
  const [searchParams, setSearchParams] = useSearchParams();
  const [mode, setMode] = useState(() => (searchParams.get('view') === 'all' ? 'all' : 'queue'));
  // The request a link asked to open in All requests, until it's found there.
  const [pendingOpenId, setPendingOpenId] = useState(() => Number(searchParams.get('open')) || null);
  const [queue, setQueue] = useState([]);
  const [allRows, setAllRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [selectedKey, setSelectedKey] = useState(null);
  const [busy, setBusy] = useState(false);
  const [bookedSuccess, setBookedSuccess] = useState(null);
  const [queuePage, setQueuePage] = useState(1);
  const [queueDateFrom, setQueueDateFrom] = useState('');
  const [queueDateTo, setQueueDateTo] = useState('');
  const [queueImpactLevel, setQueueImpactLevel] = useState('');
  const [queueSortBy, setQueueSortBy] = useState('');

  const [uploadsBySeq, setUploadsBySeq] = useState({});
  const uploadsRef = useRef(uploadsBySeq);
  uploadsRef.current = uploadsBySeq;
  // What reading each leg's chosen ticket found: { status, mismatch, filled, message, token }.
  const [ticketReads, setTicketReads] = useState({});
  const [activeSegSeq, setActiveSegSeq] = useState(null);

  const [allQ, setAllQ] = useState('');
  const [statusFilter, setStatusFilter] = useState('');
  const [allDateFrom, setAllDateFrom] = useState('');
  const [allDateTo, setAllDateTo] = useState('');
  const [allImpactLevel, setAllImpactLevel] = useState('');
  const [allSortBy, setAllSortBy] = useState('');
  const [allPage, setAllPage] = useState(1);
  const [expandedAllId, setExpandedAllId] = useState(null);
  const [preview, setPreview] = useState({ open: false, blob: null, name: '', type: '', title: '' });
  // Which travel agents have an email in Admin -> Company Profile (flight, train) — fetched once;
  // that agent's "Send to … agent" is disabled (with a tooltip) until it does.
  const [agentEmails, setAgentEmails] = useState({ flight: false, train: false });
  // The agent being sent to right now ('FLIGHT' / 'TRAIN'), or null.
  const [sendingToAgent, setSendingToAgent] = useState(null);
  // Cancelling a booked trip that hasn't started: { request, label } while the confirm is open.
  const [cancelTarget, setCancelTarget] = useState(null);
  const [cancelReason, setCancelReason] = useState('');
  const [cancelling, setCancelling] = useState(false);
  // The ticket change (cancel / reschedule an old ticket) being saved.
  const [busyTask, setBusyTask] = useState(null);

  const selectedRow = useMemo(() => queue.find((e) => e.request.id === selectedKey) || null, [queue, selectedKey]);

  useEffect(() => {
    reimbursementApi
      .travelAgentEmailConfigured()
      .then((r) => setAgentEmails({ flight: Boolean(r.data?.flight), train: Boolean(r.data?.train) }))
      .catch(() => {});
  }, []);

  useEffect(() => {
    if (!selectedRow) {
      setActiveSegSeq(null);
      return;
    }
    // The next leg the desk books (not one the employee books themselves).
    const nextUnticketed = companySegments(selectedRow.request).find((s) => !s.ticket);
    setActiveSegSeq(nextUnticketed ? nextUnticketed.seq : null);
  }, [selectedRow]);

  useEffect(() => {
    setUploadsBySeq({});
    setTicketReads({});
  }, [selectedKey]);

  function getUploadFields(seq) {
    return uploadsBySeq[seq] || EMPTY_UPLOAD_FIELDS;
  }
  // The other legs a ticket uploaded on `seq` can also go on: the company's legs still without a
  // ticket (one ticket often covers a round trip).
  function otherLegsFor(seq) {
    const req = selectedRow?.request;
    return (req?.segments || []).filter((s) => s.seq !== seq && !s.ticket && segmentBooker(s, req) !== 'SELF');
  }

  function patchUploadFields(seq, patch) {
    setUploadsBySeq((prev) => ({ ...prev, [seq]: { ...(prev[seq] || EMPTY_UPLOAD_FIELDS), ...patch } }));
  }

  // Choosing a ticket reads it: the PNR, provider and amount fill in, and a warning shows if the ticket
  // looks like it's for another leg. Choosing another file reads that one instead: values the
  // previous file filled in (unchanged since) are cleared and refilled from the new one, and so
  // are values typed while the previous file was refused. Anything else typed by hand is kept.
  async function onTicketFile(seq, file) {
    const before = ticketReads[seq];
    const fromLastFile = before?.status === 'done' ? before.values || {} : {};
    const lastRefused = before?.status === 'failed';
    const current = uploadsBySeq[seq] || EMPTY_UPLOAD_FIELDS;
    const cleared = {};
    for (const [field, value] of Object.entries(fromLastFile)) {
      if (value && current[field] === value) cleared[field] = '';
    }
    patchUploadFields(seq, { ...cleared, file });
    if (!file || !selectedRow) {
      setTicketReads((prev) => ({ ...prev, [seq]: null }));
      return;
    }
    // Typed while the last file was refused: the new ticket's values take over.
    const replaceable = new Set(Object.keys(cleared));
    if (lastRefused) ['pnr_or_booking_ref', 'provider', 'ticket_amount'].forEach((f) => replaceable.add(f));
    const token = `${seq}-${Date.now()}`;
    setTicketReads((prev) => ({ ...prev, [seq]: { status: 'reading', token } }));
    const fd = new FormData();
    fd.append('file', file);
    fd.append('leg_sequence', String(seq));
    try {
      const { data } = await reimbursementApi.travelReadTicket(selectedRow.request.id, fd);
      // What the form holds now (it may have been typed in while the ticket was being read).
      const latest = uploadsRef.current[seq] || EMPTY_UPLOAD_FIELDS;
      if (latest.file !== file) return;
      const values = {};
      for (const [field, value] of [
        ['pnr_or_booking_ref', data.pnr],
        ['provider', data.provider],
        ['ticket_amount', data.amount],
      ]) {
        if (value && (!latest[field].trim() || replaceable.has(field))) values[field] = value;
      }
      // The other legs this ticket covers, ticked with their fares (a new file's suggestion).
      const also = alsoFromRead(data.also_legs, otherLegsFor(seq));
      setUploadsBySeq((prev) =>
        (prev[seq] || EMPTY_UPLOAD_FIELDS).file !== file ? prev : { ...prev, [seq]: { ...prev[seq], ...values, also } },
      );
      setTicketReads((prev) =>
        prev[seq]?.token !== token
          ? prev
          : {
              ...prev,
              [seq]: data.pnr || data.provider || data.amount || data.mismatch
                ? { status: 'done', token, filled: Object.keys(values), values, mismatch: data.mismatch, fareSplit: data.fare_split }
                : { status: 'failed', token, message: 'Couldn’t read this ticket — type it in.' },
            },
      );
    } catch (err) {
      const d = err.response?.data?.detail;
      setTicketReads((prev) =>
        prev[seq]?.token !== token
          ? prev
          : { ...prev, [seq]: { status: 'failed', token, message: typeof d === 'string' ? d : 'Couldn’t read this ticket — type it in.' } },
      );
    }
  }

  const filteredQueue = useMemo(() => {
    const filtered = queue.filter((row) => {
      if (queueImpactLevel && row.impact_level_code !== queueImpactLevel) return false;
      const travelDate = primaryTravelDate(row.request);
      if (queueDateFrom && (!travelDate || travelDate < queueDateFrom)) return false;
      if (queueDateTo && (!travelDate || travelDate > queueDateTo)) return false;
      return true;
    });
    return sortRows(filtered, queueSortBy);
  }, [queue, queueDateFrom, queueDateTo, queueImpactLevel, queueSortBy]);

  const queueTotalPages = Math.max(1, Math.ceil(filteredQueue.length / QUEUE_PAGE_SIZE));
  const pagedQueue = useMemo(
    () => filteredQueue.slice((queuePage - 1) * QUEUE_PAGE_SIZE, queuePage * QUEUE_PAGE_SIZE),
    [filteredQueue, queuePage]
  );

  useEffect(() => {
    setQueuePage((page) => Math.min(page, queueTotalPages));
  }, [queueTotalPages]);

  useEffect(() => {
    setQueuePage(1);
  }, [queueDateFrom, queueDateTo, queueImpactLevel, queueSortBy]);

  function clearQueueFilters() {
    setQueueDateFrom('');
    setQueueDateTo('');
    setQueueImpactLevel('');
    setQueueSortBy('');
  }

  const queueFiltersActive = Boolean(queueDateFrom || queueDateTo || queueImpactLevel || queueSortBy);

  const sortedAllRows = useMemo(() => sortRows(allRows, allSortBy), [allRows, allSortBy]);

  const allTotalPages = Math.max(1, Math.ceil(sortedAllRows.length / QUEUE_PAGE_SIZE));
  const pagedAllRows = useMemo(
    () => sortedAllRows.slice((allPage - 1) * QUEUE_PAGE_SIZE, allPage * QUEUE_PAGE_SIZE),
    [sortedAllRows, allPage]
  );

  useEffect(() => {
    setAllPage((page) => Math.min(page, allTotalPages));
  }, [allTotalPages]);

  useEffect(() => {
    setAllPage(1);
  }, [allQ, statusFilter, allDateFrom, allDateTo, allImpactLevel, allSortBy]);

  // Opened from a link: once All requests has loaded, go to that request's page and open it.
  useEffect(() => {
    if (!pendingOpenId || mode !== 'all' || loading) return;
    const index = sortedAllRows.findIndex((row) => row.request.id === pendingOpenId);
    if (index >= 0) {
      setAllPage(Math.floor(index / QUEUE_PAGE_SIZE) + 1);
      setExpandedAllId(pendingOpenId);
    }
    setPendingOpenId(null);
    setSearchParams({}, { replace: true });
  }, [pendingOpenId, mode, loading, sortedAllRows, setSearchParams]);

  async function loadQueue() {
    const r = await reimbursementApi.travelDeskQueue();
    setQueue(r.data || []);
  }

  async function loadAll() {
    const r = await reimbursementApi.travelDeskAll({
      q: allQ.trim() || undefined,
      status: statusFilter.trim() || undefined,
      date_from: allDateFrom || undefined,
      date_to: allDateTo || undefined,
      impact_level: allImpactLevel || undefined,
    });
    setAllRows(r.data || []);
  }

  useEffect(() => {
    let cancelled = false;
    (async () => {
      setLoading(true);
      try {
        if (mode === 'queue') await loadQueue();
        else await loadAll();
      } catch (e) {
        if (!cancelled) {
          const d = e.response?.data?.detail;
          showToast(typeof d === 'string' ? d : 'Failed to load desk data', 'error');
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [mode]);

  useEffect(() => {
    if (mode !== 'all') return undefined;
    const t = setTimeout(() => {
      loadAll().catch(() => {});
    }, 280);
    return () => clearTimeout(t);
  }, [mode, allQ, statusFilter, allDateFrom, allDateTo, allImpactLevel]);

  async function viewTicket(ticket, title) {
    try {
      const resp = await reimbursementApi.travelTicketFileBlob(ticket.id);
      setPreview({
        open: true,
        // The ticket's id shows its trip, booking details and uploader beside the file.
        ticketId: ticket.id,
        blob: resp.data,
        name: ticket.original_filename || 'ticket.pdf',
        type: ticket.content_type || resp.headers['content-type'] || '',
        title,
      });
    } catch (e) {
      showToast('Could not open the ticket', 'error');
    }
  }

  async function viewSupportingDocument(doc) {
    try {
      const resp = await reimbursementApi.travelSupportingDocumentBlob(doc.id);
      setPreview({
        open: true,
        blob: resp.data,
        name: doc.original_filename || 'document.pdf',
        type: doc.content_type || resp.headers['content-type'] || '',
        title: doc.description || doc.original_filename || 'Supporting document',
      });
    } catch (e) {
      showToast('Could not load document preview', 'error');
    }
  }

  // Refresh whichever list is on screen so a freshly uploaded document appears right away.
  async function refreshAfterDocumentUpload() {
    if (mode === 'queue') await loadQueue();
    else await loadAll();
  }

  function askCancel(request, employeeName) {
    const route =
      request.trip_type === 'MULTI_CITY' && request.legs?.length
        ? [request.legs[0].from_city, ...request.legs.map((l) => l.to_city)].join(' → ')
        : `${request.from_city} → ${request.to_city}`;
    setCancelReason('');
    setCancelTarget({ request, label: `${employeeName ? `${employeeName}'s trip ` : 'The trip '}${route} on ${formatDate(primaryTravelDate(request))}` });
  }

  async function confirmCancel() {
    if (!cancelTarget) return;
    setCancelling(true);
    try {
      await reimbursementApi.travelDeskCancel(cancelTarget.request.id, cancelReason.trim());
      showToast('Trip cancelled. The traveller has been told in Travora.', 'success');
      if (selectedRow?.request.id === cancelTarget.request.id) setSelectedKey(null);
      setCancelTarget(null);
      if (mode === 'queue') await loadQueue();
      else await loadAll();
    } catch (e) {
      const d = e.response?.data?.detail;
      showToast(typeof d === 'string' ? d : 'Could not cancel the trip', 'error');
    } finally {
      setCancelling(false);
    }
  }

  async function onUpload(e, seq) {
    e.preventDefault();
    if (!selectedRow || (selectedRow.request.status !== 'APPROVED' && selectedRow.request.status !== 'PARTIALLY_BOOKED')) return;
    const fields = getUploadFields(seq);
    if (!fields.file) {
      showToast('Choose a ticket file', 'error');
      return;
    }
    // The fare goes into the travel spend reports, so the desk confirms it for every ticket.
    const fareMissing = fareProblem(fields);
    if (fareMissing) {
      showToast(`Enter ${fareMissing} in rupees`, 'error');
      return;
    }
    const fd = new FormData();
    fd.append('file', fields.file);
    fd.append('leg_sequence', String(seq));
    fd.append('pnr_or_booking_ref', fields.pnr_or_booking_ref || '');
    fd.append('provider', fields.provider || '');
    fd.append('ticket_amount', String(fields.ticket_amount));
    fd.append('notes_for_employee', fields.notes_for_employee || '');
    appendAlsoLegs(fd, fields);
    const done = [seq, ...alsoSeqs(fields)];
    setBusy(true);
    try {
      const bookedFor = selectedRow.employee_display_name;
      const resp = await reimbursementApi.travelUploadTicket(selectedRow.request.id, fd);
      const allDone = resp.data?.request?.status === 'BOOKED';
      setUploadsBySeq((prev) => {
        const next = { ...prev };
        done.forEach((s) => delete next[s]);
        return next;
      });
      setTicketReads((prev) => ({ ...prev, ...Object.fromEntries(done.map((s) => [s, null])) }));
      await loadQueue();
      if (allDone) {
        showToast('All legs ticketed; employee notified', 'success');
        setBookedSuccess({ name: bookedFor });
        setTimeout(() => {
          setBookedSuccess(null);
          setSelectedKey(null);
        }, 1900);
      } else {
        showToast(
          done.length > 1 ? `${done.length} legs ticketed — continue with the remaining leg(s)` : 'Leg ticketed — continue with the remaining leg(s)',
          'success',
        );
      }
    } catch (err) {
      const d = err.response?.data?.detail;
      showToast(typeof d === 'string' ? d : 'Upload failed', 'error');
    } finally {
      setBusy(false);
    }
  }

  /** A rescheduled leg's new ticket, read to fill in its details (the desk's own read-ticket). */
  async function readTaskTicket(task, file) {
    const fd = new FormData();
    fd.append('file', file);
    fd.append('leg_sequence', String(task.leg_sequence));
    const { data } = await reimbursementApi.travelReadTicket(selectedRow.request.id, fd);
    return { pnr: data.pnr, provider: data.provider, amount: data.amount, mismatch: data.mismatch };
  }

  async function submitTask(task, fields) {
    if (!selectedRow) return;
    setBusyTask(task.id);
    try {
      const fd = taskFormData(task, fields);
      if (task.kind === CANCEL) await reimbursementApi.travelDeskCancelTicket(selectedRow.request.id, task.id, fd);
      else await reimbursementApi.travelDeskRescheduleTicket(selectedRow.request.id, task.id, fd);
      showToast(task.kind === CANCEL ? 'Marked cancelled — the traveller has been told' : 'New ticket saved — the traveller has been emailed it', 'success');
      await loadQueue();
    } catch (err) {
      const d = err.response?.data?.detail;
      showToast(typeof d === 'string' ? d : 'Couldn’t save this — try again', 'error');
    } finally {
      setBusyTask(null);
    }
  }

  async function onSendToAgent(mode) {
    const agent = AGENTS[mode];
    if (!selectedRow || !agentEmails[agent.key] || sendingToAgent) return;
    setSendingToAgent(mode);
    try {
      await reimbursementApi.sendRequestToAgent(selectedRow.request.id, mode);
      showToast(
        (selectedRow.request.agent_modes || []).includes(mode) ? `Link re-sent to the ${agent.name}` : `Sent to the ${agent.name}`,
        'success',
      );
      await loadQueue();
    } catch (err) {
      const d = err.response?.data?.detail;
      showToast(typeof d === 'string' ? d : `Could not send this to the ${agent.name}`, 'error');
    } finally {
      setSendingToAgent(null);
    }
  }

  const queueCount = queue.length;

  return (
    <section className="space-y-6">
      {/* Header Panel */}
      <div className="flex flex-col md:flex-row md:items-center md:justify-between border-b border-slate-200 pb-5 gap-4">
        <div>
          <h1 className="text-xl font-bold text-slate-800">Travel Desk Agent Dashboard</h1>
          <p className="mt-1 text-xs text-slate-500">
            Handle pending employee travel ticketing requests and upload tickets. Review the{' '}
            <a href="https://intranet.example/travel-policies" className="text-brand font-semibold hover:underline" target="_blank" rel="noreferrer">
              Corporate Travel playbook
            </a>.
          </p>
        </div>

        {/* Tab Selection */}
        <div className="flex items-center gap-1 bg-slate-100 border border-slate-200 rounded-xl p-1 shrink-0 w-fit self-start md:self-center">
          <button
            type="button"
            className={`inline-flex items-center gap-2 px-4 py-1.5 rounded-lg text-xs font-bold transition-all duration-200 ${
              mode === 'queue' ? 'bg-white text-slate-800 shadow-sm' : 'text-slate-500 hover:text-slate-800'
            }`}
            onClick={() => setMode('queue')}
          >
            <span>Active Queue</span>
            {queueCount > 0 && (
              <span className="inline-flex items-center rounded-full bg-brand/10 px-1.5 py-0.5 text-[10px] font-bold text-brand">
                {queueCount}
              </span>
            )}
          </button>
          <button 
            type="button" 
            className={`inline-flex items-center gap-2 px-4 py-1.5 rounded-lg text-xs font-bold transition-all duration-200 ${
              mode === 'all' ? 'bg-white text-slate-800 shadow-sm' : 'text-slate-500 hover:text-slate-800'
            }`} 
            onClick={() => setMode('all')}
          >
            <span>All Requests</span>
          </button>
        </div>
      </div>

      {loading ? (
        <div className="flex items-center gap-2 text-slate-500 text-xs font-bold">
          <Clock className="animate-spin text-slate-400" size={15} /> Loading travel desk data...
        </div>
      ) : null}

      {!loading && mode === 'queue' ? (
        <div className="grid gap-6 lg:grid-cols-[1fr_1.1fr]">
          {/* Active Queue List */}
          <div className="space-y-3">
            {queue.length > 0 ? (
              <div className="panel flex flex-wrap items-end gap-3 rounded-xl border border-slate-200 bg-white p-3.5">
                <div className="space-y-1">
                  <span className="block text-[10px] font-bold text-slate-400 uppercase tracking-wide">From Date</span>
                  <DateInput
                    className="h-9 rounded-lg border border-slate-250 px-2.5 text-xs outline-none focus:border-slate-400 transition-all"
                    value={queueDateFrom}
                    onChange={(e) => setQueueDateFrom(e.target.value)}
                  />
                </div>
                <div className="space-y-1">
                  <span className="block text-[10px] font-bold text-slate-400 uppercase tracking-wide">To Date</span>
                  <DateInput
                    className="h-9 rounded-lg border border-slate-250 px-2.5 text-xs outline-none focus:border-slate-400 transition-all"
                    value={queueDateTo}
                    onChange={(e) => setQueueDateTo(e.target.value)}
                  />
                </div>
                <div className="space-y-1">
                  <span className="block text-[10px] font-bold text-slate-400 uppercase tracking-wide">Impact Level</span>
                  <select
                    className="h-9 rounded-lg border border-slate-250 px-2.5 text-xs outline-none bg-white focus:border-slate-400 transition-all"
                    value={queueImpactLevel}
                    onChange={(e) => setQueueImpactLevel(e.target.value)}
                  >
                    <option value="">Any level</option>
                    {IMPACT_LEVELS.map((lvl) => (
                      <option key={lvl} value={lvl}>{lvl}</option>
                    ))}
                  </select>
                </div>
                <div className="space-y-1">
                  <span className="block text-[10px] font-bold text-slate-400 uppercase tracking-wide">Sort By</span>
                  <select
                    className="h-9 rounded-lg border border-slate-250 px-2.5 text-xs outline-none bg-white focus:border-slate-400 transition-all"
                    value={queueSortBy}
                    onChange={(e) => setQueueSortBy(e.target.value)}
                  >
                    {SORT_OPTIONS.map((opt) => (
                      <option key={opt.value} value={opt.value}>{opt.label}</option>
                    ))}
                  </select>
                </div>
                {queueFiltersActive ? (
                  <button
                    type="button"
                    className="h-9 rounded-lg px-3 text-xs font-bold text-slate-500 hover:text-slate-800 transition-colors"
                    onClick={clearQueueFilters}
                  >
                    Clear filters
                  </button>
                ) : null}
              </div>
            ) : null}

            {(queue || []).length === 0 ? (
              <div className="panel rounded-xl border border-slate-200 bg-white p-5 text-center text-xs font-semibold text-slate-400">
                No active requests in queue.
              </div>
            ) : filteredQueue.length === 0 ? (
              <div className="panel rounded-xl border border-slate-200 bg-white p-5 text-center text-xs font-semibold text-slate-400">
                No requests match the selected filters.
              </div>
            ) : (
              pagedQueue.map((row) => {
                const isSelected = selectedKey === row.request.id;
                const statusDetails = getStatusDetails(row.request.status);
                
                return (
                  <button
                    key={row.request.id}
                    type="button"
                    onClick={() => setSelectedKey(row.request.id)}
                    className={`panel block w-full rounded-xl border-2 p-4 text-left transition-all duration-200 bg-white hover:border-brand/45 hover:shadow-md ${
                      isSelected ? 'border-brand ring-1 ring-brand/10 shadow-sm' : 'border-slate-100'
                    }`}
                  >
                    <div className="flex items-start justify-between gap-3">
                      <div className="space-y-1.5">
                        <div className="text-xs font-bold text-slate-800">
                          {row.employee_display_name || 'Corporate Employee'}
                        </div>
                        
                        <div className="text-[11px] font-bold text-slate-600 flex flex-col gap-1.5">
                          {row.request.trip_type === 'MULTI_CITY' && row.request.legs && row.request.legs.length > 0 ? (
                            row.request.legs.map((leg, i) => (
                              <div key={i} className="flex items-center gap-1.5">
                                <ModeIcon mode={leg.travel_mode || row.request.travel_mode} className="text-slate-400 shrink-0" />
                                <span>{leg.from_city}</span>
                                <ArrowRight size={10} className="text-slate-400" />
                                <span>{leg.to_city}</span>
                                <span className="text-slate-400 font-normal ml-1">({formatDate(leg.travel_date)})</span>
                              </div>
                            ))
                          ) : (
                            <div className="flex items-center gap-1.5">
                              <ModeIcon mode={row.request.travel_mode} className="text-slate-400 shrink-0" />
                              <span>{row.request.from_city}</span>
                              <ArrowRight size={10} className="text-slate-400" />
                              <span>{row.request.to_city}</span>
                              {row.request.trip_type === 'ROUND_TRIP' && (
                                <span className="ml-1 inline-flex items-center rounded-sm bg-slate-100 px-1.5 py-0.5 text-[9px] font-medium text-slate-600">Round Trip</span>
                              )}
                            </div>
                          )}
                        </div>
                        
                        <div className="text-[10px] font-medium text-slate-500 flex items-center gap-2">
                          <span className="bg-slate-100 rounded px-1.5 py-0.5">{formatDate(row.request.travel_date)}</span>
                          <span>•</span>
                          <span>Impact: <strong className="text-slate-700">{row.impact_level_code}</strong></span>
                        </div>
                      </div>

                      <div className="flex flex-col items-end gap-1">
                        <span className={`inline-flex items-center whitespace-nowrap rounded-full px-2 py-0.5 text-[9px] font-bold tracking-tight uppercase ${statusDetails.bg}`}>
                          {statusDetails.label}
                        </span>
                        {withAgentPillVisible(row.request) ? (
                          <span className="inline-flex items-center whitespace-nowrap rounded-full bg-violet-100 px-2 py-0.5 text-[9px] font-bold uppercase tracking-tight text-violet-700">
                            With agent
                          </span>
                        ) : null}
                        {row.request.open_change ? (
                          <span className="inline-flex items-center whitespace-nowrap rounded-full bg-amber-50 px-2 py-0.5 text-[9px] font-bold uppercase tracking-tight text-amber-800">
                            Change waiting
                          </span>
                        ) : null}
                        {openTasks(row.request.tasks, 'COMPANY').length ? (
                          <span className="inline-flex items-center whitespace-nowrap rounded-full bg-rose-50 px-2 py-0.5 text-[9px] font-bold uppercase tracking-tight text-rose-700">
                            Tickets to change
                          </span>
                        ) : null}
                      </div>
                    </div>
                  </button>
                );
              })
            )}
            {filteredQueue.length > QUEUE_PAGE_SIZE ? (
              <div className="panel flex items-center justify-between rounded-xl border border-slate-200 bg-white px-4 py-3 text-xs font-medium text-slate-500">
                <span>
                  Showing {(queuePage - 1) * QUEUE_PAGE_SIZE + 1}
                  –{Math.min(queuePage * QUEUE_PAGE_SIZE, filteredQueue.length)} of {filteredQueue.length} requests
                </span>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    className="btn-secondary px-3 py-1.5 text-xs disabled:opacity-50"
                    onClick={() => setQueuePage((page) => Math.max(1, page - 1))}
                    disabled={queuePage <= 1}
                  >
                    Previous
                  </button>
                  <span className="text-slate-600">Page {queuePage} of {queueTotalPages}</span>
                  <button
                    type="button"
                    className="btn-secondary px-3 py-1.5 text-xs disabled:opacity-50"
                    onClick={() => setQueuePage((page) => Math.min(queueTotalPages, page + 1))}
                    disabled={queuePage >= queueTotalPages}
                  >
                    Next
                  </button>
                </div>
              </div>
            ) : null}
          </div>

          {/* Details & Actions Panel */}
          <div className="panel sticky top-[calc(var(--app-nav-h,56px)+8px)] self-start transition-[top] duration-200 max-h-[calc(100vh-5.5rem)] overflow-y-auto rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
            {bookedSuccess ? (
              <div className="flex flex-col items-center justify-center py-20 text-center">
                <div className="relative flex h-16 w-16 items-center justify-center">
                  <span className="absolute inline-flex h-16 w-16 animate-ping rounded-full bg-emerald-400 opacity-60" />
                  <span className="relative inline-flex h-14 w-14 items-center justify-center rounded-full bg-emerald-500 animate-fade-scale shadow-lg shadow-emerald-500/30">
                    <CheckCircle2 size={30} className="text-white" strokeWidth={2.5} />
                  </span>
                </div>
                <h3 className="mt-5 text-sm font-bold text-slate-800 animate-slide-up-fade">Ticket booked & employee notified</h3>
                <p className="mt-1.5 text-xs text-slate-500 max-w-[240px] animate-slide-up-fade">
                  {bookedSuccess.name} will see the confirmed itinerary in their travel requests.
                </p>
              </div>
            ) : !selectedRow ? (
              <div className="flex flex-col items-center justify-center py-20 text-slate-400">
                <FileText size={32} strokeWidth={1.5} />
                <p className="mt-3 text-xs font-bold">Select a request from the active queue to review</p>
              </div>
            ) : (
              <div className="space-y-5">
                <div className="border-b border-slate-100 pb-3">
                  <span className="text-[10px] font-bold text-brand uppercase tracking-wider">Ticketing details</span>
                  <h2 className="text-sm font-bold text-slate-800 mt-0.5">{selectedRow.employee_display_name}</h2>
                </div>
                {/* Routing Visualization */}
                <div className="rounded-lg bg-slate-50 border border-slate-100 p-4">
                  {selectedRow.request.trip_type === 'MULTI_CITY' && selectedRow.request.legs && selectedRow.request.legs.length > 0 ? (
                    <div className="flex flex-col gap-4">
                      {selectedRow.request.legs.map((leg, i) => (
                        <div key={i} className="flex items-center justify-between px-3 relative">
                          <div className="text-center">
                            <div className="text-xs font-bold text-slate-800">{leg.from_city}</div>
                            <div className="text-[9px] font-bold text-slate-400 uppercase mt-0.5">Origin</div>
                          </div>
                          <div className="flex-1 border-t-2 border-dashed border-slate-200 mx-4 relative flex items-center justify-center">
                            <div className="absolute -top-3.5 bg-slate-50 p-1 rounded-full text-slate-400 border border-slate-200">
                              <ModeIcon mode={leg.travel_mode || selectedRow.request.travel_mode} />
                            </div>
                            <div className="absolute -top-6 text-[9px] font-bold text-slate-400 bg-slate-50 px-1">{formatDate(leg.travel_date)}</div>
                          </div>
                          <div className="text-center">
                            <div className="text-xs font-bold text-slate-800">{leg.to_city}</div>
                            <div className="text-[9px] font-bold text-slate-400 uppercase mt-0.5">Destination</div>
                          </div>
                        </div>
                      ))}
                    </div>
                  ) : (
                    <div className="flex items-center justify-between px-3">
                      <div className="text-center">
                        <div className="text-xs font-bold text-slate-800">{selectedRow.request.from_city}</div>
                        <div className="text-[9px] font-bold text-slate-400 uppercase mt-0.5">Origin</div>
                      </div>
                      <div className="flex-1 border-t-2 border-dashed border-slate-200 mx-4 relative flex items-center justify-center">
                        <div className="absolute -top-3.5 bg-slate-50 p-1 rounded-full text-slate-400 border border-slate-200">
                          <ModeIcon mode={selectedRow.request.travel_mode} />
                        </div>
                      </div>
                      <div className="text-center">
                        <div className="text-xs font-bold text-slate-800">{selectedRow.request.to_city}</div>
                        <div className="text-[9px] font-bold text-slate-400 uppercase mt-0.5">Destination</div>
                      </div>
                    </div>
                  )}

                  <div className="grid grid-cols-2 gap-4 mt-4 border-t border-slate-200/60 pt-3 text-[11px] font-medium text-slate-600">
                    <div>
                      <span className="text-slate-400 font-semibold block uppercase text-[9px]">Travel Date</span>
                      <span className="font-bold text-slate-700">{formatDate(primaryTravelDate(selectedRow.request))}</span>
                    </div>
                    {selectedRow.request.return_date && (
                      <div>
                        <span className="text-slate-400 font-semibold block uppercase text-[9px]">Return Date</span>
                        <span className="font-bold text-slate-700">{formatDate(selectedRow.request.return_date)}</span>
                      </div>
                    )}
                    <div>
                      <span className="text-slate-400 font-semibold block uppercase text-[9px]">Travel Type</span>
                      <span className="font-bold text-slate-700">
                        {selectedRow.request.travel_type === 'PROJECT'
                          ? `Project${selectedRow.request.project_code ? ` · ${selectedRow.request.project_code}` : ''}`
                          : 'Non-project'}
                      </span>
                    </div>
                    <div>
                      <span className="text-slate-400 font-semibold block uppercase text-[9px]">Requested Mode</span>
                      <span className="font-bold text-slate-700">
                        {selectedRow.request.trip_type === 'MULTI_CITY' && selectedRow.request.legs?.length > 0
                          ? [...new Set(selectedRow.request.legs.map((leg) => leg.travel_mode || selectedRow.request.travel_mode))].join(', ')
                          : selectedRow.request.travel_mode}
                      </span>
                    </div>
                  </div>
                </div>

                {/* Book in the name as per the traveller's ID. */}
                <TravellerId request={selectedRow.request} compact />

                {deskCanCancel(selectedRow.request) ? (
                  <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-rose-100 bg-rose-50/40 px-3 py-2">
                    <span className="text-[11px] font-medium text-slate-600">Trip called off? Cancel it so it can&apos;t be claimed.</span>
                    <button
                      type="button"
                      onClick={() => askCancel(selectedRow.request, selectedRow.employee_display_name)}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-rose-200 bg-white px-2.5 py-1 text-[11px] font-bold text-rose-700 hover:bg-rose-50"
                    >
                      <Ban size={12} /> Cancel trip
                    </button>
                  </div>
                ) : null}

                <EditedByAdminNote edits={selectedRow.request.admin_edits} />

                {selectedRow.request.open_change ? (
                  <p className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-[11px] font-medium text-amber-900">
                    <b>{selectedRow.request.open_change.reference}</b> is waiting for approval. Until it&apos;s approved, book the trip as it stands below.
                  </p>
                ) : null}
                {selectedRow.request.changes_count || selectedRow.request.open_change ? (
                  <TripChangeHistory
                    key={selectedRow.request.id}
                    requestId={selectedRow.request.id}
                    viewer="desk"
                    quiet
                    refreshKey={(selectedRow.request.tasks || []).filter((t) => t.status === 'OPEN').length}
                  />
                ) : null}
                {(() => {
                  const tasks = openTasks(selectedRow.request.tasks, 'COMPANY');
                  const agentModes = selectedRow.request.agent_modes || [];
                  const withAgents = tasks.filter((t) => whoDoes(t, { agentModes }) !== 'the Travel Desk');
                  return (
                    <TicketTasksSection
                      key={selectedRow.request.id}
                      tasks={tasks}
                      title="Tickets to cancel or reschedule"
                      intro={
                        withAgents.length
                          ? `An approved change left these. ${withAgents.length === tasks.length ? 'They’re' : 'Some are'} on the agent’s link — do one here only if the agent can’t. Enter the charges (0 if none).`
                          : 'An approved change left these. Enter the charges (0 if none).'
                      }
                      onRead={readTaskTicket}
                      onSubmit={submitTask}
                      busyId={busyTask}
                      className="rounded-xl border border-amber-200 bg-amber-50/40 p-3"
                    />
                  );
                })()}

                {selectedRow.request.purpose && (
                  <div className="space-y-0.5">
                    <span className="block text-[10px] font-bold text-slate-400 uppercase tracking-wide">Travel Purpose</span>
                    <p className="text-xs text-slate-700 font-medium">{selectedRow.request.purpose}</p>
                  </div>
                )}

                {selectedRow.request.notes && (
                  <div className="space-y-0.5">
                    <span className="block text-[10px] font-bold text-slate-400 uppercase tracking-wide">Employee Notes</span>
                    <p className="text-xs text-slate-700 bg-amber-50/40 border border-amber-100 rounded-lg p-2.5 font-medium">{selectedRow.request.notes}</p>
                  </div>
                )}

                {/* Status APPROVED / PARTIALLY_BOOKED: per-segment ticketing */}
                {selectedRow.request.status === 'APPROVED' || selectedRow.request.status === 'PARTIALLY_BOOKED' ? (
                  <div className="mt-5 border-t border-slate-150 pt-4 space-y-3">
                    {(() => {
                      const segments = selectedRow.request.segments || [];
                      const doneCount = segments.filter((s) => s.ticket).length;
                      return (
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="text-xs font-bold text-slate-800 flex items-center gap-1.5">
                            <UploadCloud size={14} className="text-brand" />
                            <span>
                              Upload Ticketing Confirmation
                              {segments.length > 1 ? ` (${doneCount}/${segments.length} legs done)` : ''}
                            </span>
                          </div>
                          <span className="flex flex-wrap items-center gap-1.5">
                            {agentModesOf(selectedRow.request).map((mode) => {
                              const agent = AGENTS[mode];
                              const configured = agentEmails[agent.key];
                              return (
                                <span key={mode} title={configured ? undefined : `Set a ${agent.name} email in Admin → Company Profile first`}>
                                  <button
                                    type="button"
                                    className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-[11px] font-bold text-slate-700 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50 transition-colors"
                                    onClick={() => onSendToAgent(mode)}
                                    disabled={!configured || Boolean(sendingToAgent)}
                                  >
                                    <Send size={12} />
                                    {sendingToAgent === mode
                                      ? 'Sending…'
                                      : `${(selectedRow.request.agent_modes || []).includes(mode) ? 'Resend' : 'Send'} to ${agent.name}`}
                                  </button>
                                </span>
                              );
                            })}
                          </span>
                        </div>
                      );
                    })()}
                    {deskLegCount(selectedRow.request) ? (
                      <p className="text-[11px] text-slate-500">
                        {deskLegCount(selectedRow.request) === 1 ? 'The bus leg has' : 'The bus legs have'} no agent: book{' '}
                        {deskLegCount(selectedRow.request) === 1 ? 'it' : 'them'} here.
                      </p>
                    ) : null}

                    {isMixed(selectedRow.request) ? (
                      <p className="text-[11px] text-slate-500">
                        The employee books{' '}
                        {selectedRow.request.segments.filter((s) => segmentBooker(s, selectedRow.request) === 'SELF').length === 1
                          ? 'one leg'
                          : 'some legs'}{' '}
                        themselves and uploads those tickets.
                      </p>
                    ) : null}
                    {(selectedRow.request.segments || []).map((seg) => {
                      // Ticked on another leg's form: it goes on that ticket.
                      const coveredBy = (selectedRow.request.segments || []).find(
                        (o) => o.seq !== seg.seq && !seg.ticket && seg.seq in (uploadsBySeq[o.seq]?.also || {}),
                      );
                      if (coveredBy) {
                        return (
                          <div key={seg.seq} className="rounded-lg border border-brand/20 bg-brand/5 p-3 text-[11px] font-bold text-brand">
                            {seg.label} — on the same ticket as {coveredBy.label}
                          </div>
                        );
                      }
                      if (!seg.ticket && segmentBooker(seg, selectedRow.request) === 'SELF') {
                        // The employee's own leg: nothing for the desk to upload.
                        return (
                          <div key={seg.seq} className="rounded-lg border border-sky-100 bg-sky-50/60 p-3 text-[11px] font-bold text-sky-800">
                            {seg.label} — booked by the employee, waiting for their ticket
                          </div>
                        );
                      }
                      if (seg.ticket && openTasks(selectedRow.request.tasks).some((t) => t.kind === 'RESCHEDULE' && t.leg_sequence === seg.seq)) {
                        return (
                          <div key={seg.seq} className="rounded-lg border border-amber-200 bg-amber-50/60 p-3 text-[11px] font-bold text-amber-900">
                            {seg.label} — being rescheduled (PNR {seg.ticket.pnr_or_booking_ref || '—'}); its new ticket goes in with the change above
                          </div>
                        );
                      }
                      if (seg.ticket) {
                        const peers = sameTicketPeers(selectedRow.request.segments).get(seg.seq);
                        return (
                          <div key={seg.seq} className="rounded-lg border border-emerald-200 bg-emerald-50/60 p-3 flex items-start gap-2">
                            <CheckCircle2 size={14} className="text-emerald-600 mt-0.5 shrink-0" />
                            <div className="min-w-0 flex-1 text-[11px] text-emerald-800">
                              <div className="font-bold">{seg.label}</div>
                              <div className="text-emerald-700/80">
                                PNR {seg.ticket.pnr_or_booking_ref || '—'}
                                {peers ? ` · same ticket as ${peers.map((o) => o.label).join(', ')}` : ''}
                              </div>
                            </div>
                            <button
                              type="button"
                              onClick={() => viewTicket(seg.ticket, `Ticket · ${seg.label}`)}
                              className="inline-flex shrink-0 items-center gap-1 rounded-md border border-emerald-200 bg-white px-2 py-1 text-[10.5px] font-bold text-emerald-800 hover:bg-emerald-50"
                            >
                              <Eye size={11} /> View
                            </button>
                          </div>
                        );
                      }
                      if (activeSegSeq !== seg.seq) {
                        return (
                          <button
                            key={seg.seq}
                            type="button"
                            onClick={() => setActiveSegSeq(seg.seq)}
                            className="w-full rounded-lg border border-dashed border-slate-250 p-3 text-left text-[11px] font-bold text-slate-500 hover:border-brand/50 hover:text-brand transition-colors"
                          >
                            {seg.label} — ticket not yet uploaded
                          </button>
                        );
                      }
                      return (
                        <SegmentUploadForm
                          key={seg.seq}
                          seg={seg}
                          pick={(selectedRow.request.leg_picks || []).find((p) => p.seq === seg.seq)}
                          fields={getUploadFields(seg.seq)}
                          onChange={(patch) => patchUploadFields(seg.seq, patch)}
                          onFile={(file) => onTicketFile(seg.seq, file)}
                          read={ticketReads[seg.seq]}
                          onSubmit={(e) => onUpload(e, seg.seq)}
                          busy={busy}
                          isOnlySegment={(selectedRow.request.segments || []).length === 1}
                          otherLegs={otherLegsFor(seg.seq)}
                        />
                      );
                    })}
                  </div>
                ) : (
                  selectedRow.request.status !== 'PENDING' && selectedRow.request.status !== 'APPROVED' && !openTasks(selectedRow.request.tasks, 'COMPANY').length ? (
                    <div className="mt-5 border-t border-slate-100 pt-4 flex items-start gap-2 rounded-lg bg-slate-50 border border-slate-200/50 p-3 text-xs font-bold text-slate-600">
                      <AlertCircle className="text-slate-400 mt-0.5 shrink-0" size={14} />
                      <span>This request is in status {selectedRow.request.status} and cannot be processed further.</span>
                    </div>
                  ) : null
                )}

                <div className="mt-4">
                  <AdditionalDocumentsSection
                    request={selectedRow.request}
                    onUploaded={refreshAfterDocumentUpload}
                    onViewDocument={viewSupportingDocument}
                  />
                </div>
              </div>
            )}
          </div>
        </div>
      ) : null}

      {!loading && mode === 'all' ? (
        <div className="panel rounded-xl border border-slate-200 bg-white overflow-hidden shadow-sm">
          {/* Filters Bar */}
          <div className="flex flex-wrap items-end gap-4 border-b border-slate-100 px-5 py-4 bg-slate-50/50">
            <div className="space-y-1 shrink-0">
              <span className="block text-[10px] font-bold text-slate-500 uppercase tracking-wider">Search Records</span>
              <div className="relative">
                <input 
                  className="w-56 h-9 pl-8 pr-3 text-xs rounded-lg border border-slate-250 focus:border-slate-400 outline-none bg-white transition-all" 
                  value={allQ} 
                  onChange={(e) => setAllQ(e.target.value)} 
                  placeholder="City, traveler email, name" 
                />
                <Search className="absolute left-2.5 top-1/2 -translate-y-1/2 text-slate-400" size={13} />
              </div>
            </div>
            
            <div className="space-y-1 shrink-0">
              <span className="block text-[10px] font-bold text-slate-500 uppercase tracking-wider">Filter Status</span>
              <select
                className="w-44 h-9 px-3 text-xs rounded-lg border border-slate-250 focus:border-slate-400 outline-none bg-white transition-all"
                value={statusFilter}
                onChange={(e) => setStatusFilter(e.target.value)}
              >
                <option value="">All requests</option>
                <option value="PENDING">PENDING</option>
                <option value="PENDING_EXCEPTION">PENDING_EXCEPTION</option>
                <option value="APPROVED">APPROVED</option>
                <option value="PARTIALLY_BOOKED">PARTIALLY_BOOKED</option>
                <option value="BOOKED">BOOKED</option>
                <option value="REJECTED">REJECTED</option>
                <option value="CANCELLED">CANCELLED</option>
              </select>
            </div>

            <div className="space-y-1 shrink-0">
              <span className="block text-[10px] font-bold text-slate-500 uppercase tracking-wider">From Date</span>
              <DateInput
                className="h-9 rounded-lg border border-slate-250 px-2.5 text-xs outline-none focus:border-slate-400 bg-white transition-all"
                value={allDateFrom}
                onChange={(e) => setAllDateFrom(e.target.value)}
              />
            </div>
            <div className="space-y-1 shrink-0">
              <span className="block text-[10px] font-bold text-slate-500 uppercase tracking-wider">To Date</span>
              <DateInput
                className="h-9 rounded-lg border border-slate-250 px-2.5 text-xs outline-none focus:border-slate-400 bg-white transition-all"
                value={allDateTo}
                onChange={(e) => setAllDateTo(e.target.value)}
              />
            </div>
            <div className="space-y-1 shrink-0">
              <span className="block text-[10px] font-bold text-slate-500 uppercase tracking-wider">Impact Level</span>
              <select
                className="w-32 h-9 px-3 text-xs rounded-lg border border-slate-250 focus:border-slate-400 outline-none bg-white transition-all"
                value={allImpactLevel}
                onChange={(e) => setAllImpactLevel(e.target.value)}
              >
                <option value="">Any level</option>
                {IMPACT_LEVELS.map((lvl) => (
                  <option key={lvl} value={lvl}>{lvl}</option>
                ))}
              </select>
            </div>
            <div className="space-y-1 shrink-0">
              <span className="block text-[10px] font-bold text-slate-500 uppercase tracking-wider">Sort By</span>
              <select
                className="h-9 px-3 text-xs rounded-lg border border-slate-250 focus:border-slate-400 outline-none bg-white transition-all"
                value={allSortBy}
                onChange={(e) => setAllSortBy(e.target.value)}
              >
                {SORT_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>{opt.label}</option>
                ))}
              </select>
            </div>
            {(allDateFrom || allDateTo || allImpactLevel || allSortBy) ? (
              <button
                type="button"
                className="h-9 rounded-lg px-3 text-xs font-bold text-slate-500 hover:text-slate-800 transition-colors"
                onClick={() => {
                  setAllDateFrom('');
                  setAllDateTo('');
                  setAllSortBy('');
                  setAllImpactLevel('');
                }}
              >
                Clear filters
              </button>
            ) : null}
          </div>

          {/* Table Container */}
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs border-collapse">
              <thead>
                <tr className="border-b border-slate-200 bg-slate-100/60 text-center text-[10px] font-bold text-slate-500 uppercase tracking-wider">
                  <th className="px-5 py-3 whitespace-nowrap">S. No</th>
                  <th className="px-5 py-3">Employee</th>
                  <th className="px-5 py-3">Submitted</th>
                  <th className="px-5 py-3">Travel Date</th>
                  <th className="px-5 py-3">Route</th>
                  <th className="px-5 py-3">Mode</th>
                  <th className="px-5 py-3">Impact Level</th>
                  <th className="px-5 py-3">Status</th>
                  <th className="w-10 px-2 py-3" />
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-150 font-medium text-slate-700">
                {(allRows || []).length === 0 ? (
                  <tr>
                    <td colSpan={9} className="px-5 py-8 text-center text-slate-400 italic">
                      No matching records located.
                    </td>
                  </tr>
                ) : (
                  pagedAllRows.map(({ request: r, employee_display_name, impact_level_code }, index) => {
                    const statusDetails = getStatusDetails(r.status, r);
                    // A booked trip the desk cancelled: greyed and struck through, and it doesn't open.
                    const cancelledBooking = isCancelledBooking(r);
                    const isExpanded = expandedAllId === r.id && !cancelledBooking;
                    const struck = cancelledBooking ? 'line-through decoration-slate-500 opacity-50' : '';
                    const ticketCount = (r.segments || []).filter((s) => s.ticket).length;
                    const opensTickets = ticketCount > 0 || r.booked_by === 'SELF' || r.booked_by === 'MIXED';

                    return (
                      <Fragment key={r.id}>
                      <tr className={cancelledBooking ? 'bg-slate-50' : 'hover:bg-slate-50/50 transition-colors'}>
                        <td className="px-5 py-3 text-center text-slate-500">
                          {(allPage - 1) * QUEUE_PAGE_SIZE + index + 1}
                        </td>
                        <td className={`whitespace-nowrap px-5 py-3 text-center font-bold text-slate-800 ${struck}`}>
                          {employee_display_name || '—'}
                        </td>
                        <td className={`whitespace-nowrap px-5 py-3 text-center ${struck}`}>
                          {r.requested_at ? formatDatetime(r.requested_at) : '—'}
                        </td>
                        <td className={`whitespace-nowrap px-5 py-3 text-center ${struck}`}>
                          {formatDate(r.trip_type === 'MULTI_CITY' && r.legs?.length > 0 ? r.legs[0].travel_date : r.travel_date)}
                        </td>
                        <td className={`px-5 py-3 text-center ${struck}`}>
                          {r.trip_type === 'MULTI_CITY' && r.legs && r.legs.length > 0 ? (
                            <div className="flex flex-col items-center gap-1">
                              {r.legs.map((leg, i) => (
                                <div key={i} className="flex items-center gap-1 font-bold text-slate-800 text-[11px]">
                                  <span>{leg.from_city}</span>
                                  <ArrowRight size={8} className="text-slate-400" />
                                  <span>{leg.to_city}</span>
                                  <span className="text-slate-400 font-normal ml-1">({formatDate(leg.travel_date)})</span>
                                </div>
                              ))}
                              <div className="mt-0.5"><span className="inline-flex items-center rounded-sm bg-slate-100 px-1.5 py-0.5 text-[9px] font-medium text-slate-600">Multi City</span></div>
                            </div>
                          ) : (
                            <div className="flex items-center justify-center gap-1 font-bold text-slate-800">
                              <span>{r.from_city}</span>
                              <ArrowRight size={10} className="text-slate-400" />
                              <span>{r.to_city}</span>
                              {r.trip_type === 'ROUND_TRIP' && (
                                <span className="ml-1 inline-flex items-center rounded-sm bg-slate-100 px-1.5 py-0.5 text-[9px] font-medium text-slate-600">Round Trip</span>
                              )}
                            </div>
                          )}
                        </td>
                        <td className={`px-5 py-3 text-center ${struck}`}>
                          {r.trip_type === 'MULTI_CITY' && r.legs?.length > 0 ? (
                            <div className="flex flex-wrap items-center justify-center gap-x-2 gap-y-1">
                              {[...new Set(r.legs.map((leg) => leg.travel_mode || r.travel_mode))].map((m) => (
                                <span key={m} className="flex items-center gap-1">
                                  <ModeIcon mode={m} className="text-slate-400" />
                                  <span>{m}</span>
                                </span>
                              ))}
                            </div>
                          ) : (
                            <div className="flex items-center justify-center gap-1.5">
                              <ModeIcon mode={r.travel_mode} className="text-slate-400" />
                              <span>{r.travel_mode}</span>
                            </div>
                          )}
                        </td>
                        <td className={`px-5 py-3 text-center ${cancelledBooking ? 'opacity-50' : ''}`}>
                          <span className="badge badge-draft text-[10px]">
                            {impact_level_code || '—'}
                          </span>
                        </td>
                        <td className="whitespace-nowrap px-5 py-3 text-center">
                          <div className="flex flex-col items-center gap-1">
                            <span className={`inline-flex items-center whitespace-nowrap rounded-full px-2 py-0.5 text-[9px] font-bold tracking-tight uppercase ${statusDetails.bg}`}>
                              {statusDetails.label}
                            </span>
                            {withAgentPillVisible(r) ? (
                              <span className="inline-flex items-center whitespace-nowrap rounded-full bg-violet-100 px-2 py-0.5 text-[9px] font-bold uppercase tracking-tight text-violet-700">
                                With agent
                              </span>
                            ) : null}
                            {cancelledBooking ? <span className="text-[10px] font-semibold text-slate-400">after booking</span> : null}
                            {r.booked_by === 'SELF' || isMixed(r) ? (
                              <span className="inline-flex items-center whitespace-nowrap rounded-full bg-sky-50 px-2 py-0.5 text-[9px] font-bold uppercase tracking-tight text-sky-700">
                                {r.booked_by === 'SELF' ? 'Self-booked' : 'Partly self-booked'}
                              </span>
                            ) : null}
                            {r.open_change ? (
                              <span className="inline-flex items-center whitespace-nowrap rounded-full bg-amber-50 px-2 py-0.5 text-[9px] font-bold uppercase tracking-tight text-amber-800">
                                Change waiting
                              </span>
                            ) : null}
                            {ticketCount && !cancelledBooking ? (
                              <button
                                type="button"
                                onClick={() => setExpandedAllId(isExpanded ? null : r.id)}
                                aria-expanded={isExpanded}
                                className="mt-0.5 inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-1.5 py-0.5 text-[10px] font-bold text-slate-700 hover:bg-slate-50"
                              >
                                <Ticket size={10} /> {isExpanded ? 'Hide' : 'View'} ticket{ticketCount === 1 ? '' : 's'}
                              </button>
                            ) : null}
                            {deskCanCancel(r) ? (
                              <button
                                type="button"
                                onClick={() => askCancel(r, employee_display_name)}
                                className="mt-0.5 inline-flex items-center gap-1 rounded-md border border-rose-200 bg-white px-1.5 py-0.5 text-[10px] font-bold text-rose-700 hover:bg-rose-50"
                              >
                                <Ban size={10} /> Cancel trip
                              </button>
                            ) : null}
                          </div>
                        </td>
                        <td className="px-2 py-3 text-center">
                          {!cancelledBooking && (SUPPORTING_DOC_STATUSES.includes(r.status) || r.supporting_documents?.length || ticketCount) ? (
                            <button
                              type="button"
                              className="flex h-6 w-6 items-center justify-center rounded-lg text-amber-600 hover:bg-amber-50 transition-colors"
                              onClick={() => setExpandedAllId(isExpanded ? null : r.id)}
                              aria-label={
                                opensTickets
                                  ? `${isExpanded ? 'Hide' : 'Show'} tickets and additional documents`
                                  : `${isExpanded ? 'Hide' : 'Show'} additional documents`
                              }
                              title={opensTickets ? 'Tickets and additional documents' : 'Additional documents'}
                            >
                              {isExpanded ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
                            </button>
                          ) : null}
                        </td>
                      </tr>
                      {isExpanded ? (
                        <tr className="bg-slate-50/60">
                          <td colSpan={9} className="px-5 py-4">
                            {/* Below lg the table scrolls sideways: the panel stays put at the visible width. */}
                            <div
                              className={`grid grid-cols-1 items-start gap-4 max-lg:sticky max-lg:left-4 max-lg:w-[calc(100vw-4.5rem)] ${
                                opensTickets ? 'lg:grid-cols-2' : 'max-w-2xl'
                              }`}
                            >
                              <RequestTickets request={r} name={employee_display_name || 'the employee'} onView={viewTicket} />
                              <AdditionalDocumentsSection
                                request={r}
                                onUploaded={refreshAfterDocumentUpload}
                                onViewDocument={viewSupportingDocument}
                              />
                            </div>
                            {/* A booked trip has left the queue: its changes (and what each ticket cost) stay visible here. */}
                            {r.changes_count || r.open_change ? (
                              <div className="mt-4 max-lg:sticky max-lg:left-4 max-lg:w-[calc(100vw-4.5rem)]">
                                <TripChangeHistory key={r.id} requestId={r.id} viewer="desk" quiet />
                              </div>
                            ) : null}
                          </td>
                        </tr>
                      ) : null}
                      </Fragment>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>

          {sortedAllRows.length > QUEUE_PAGE_SIZE ? (
            <div className="flex items-center justify-between border-t border-slate-100 px-5 py-3 text-xs font-medium text-slate-500">
              <span>
                Showing {(allPage - 1) * QUEUE_PAGE_SIZE + 1}
                –{Math.min(allPage * QUEUE_PAGE_SIZE, sortedAllRows.length)} of {sortedAllRows.length} requests
              </span>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  className="btn-secondary px-3 py-1.5 text-xs disabled:opacity-50"
                  onClick={() => setAllPage((page) => Math.max(1, page - 1))}
                  disabled={allPage <= 1}
                >
                  Previous
                </button>
                <span className="text-slate-600">Page {allPage} of {allTotalPages}</span>
                <button
                  type="button"
                  className="btn-secondary px-3 py-1.5 text-xs disabled:opacity-50"
                  onClick={() => setAllPage((page) => Math.min(allTotalPages, page + 1))}
                  disabled={allPage >= allTotalPages}
                >
                  Next
                </button>
              </div>
            </div>
          ) : null}
        </div>
      ) : null}

      <ConfirmDialog
        open={Boolean(cancelTarget)}
        title={cancelTarget?.request.status === 'APPROVED' ? 'Cancel this trip?' : 'Cancel this booked trip?'}
        description={
          cancelTarget?.request.status === 'APPROVED'
            ? `${cancelTarget?.label || 'This trip'} will be cancelled before it's booked, and can't be claimed. The travel agent's booking link stops working, but nobody is emailed: if the agent may have started booking, tell them yourself. The traveller is told in Travora.`
            : `${cancelTarget?.label || 'This trip'} will be cancelled and can't be claimed. The traveller is told in Travora, and it moves to their past trips as cancelled. Cancel the tickets with the airline, railway or bus operator yourself.`
        }
        confirmLabel={cancelling ? 'Cancelling…' : 'Cancel trip'}
        busy={cancelling}
        onCancel={() => (cancelling ? null : setCancelTarget(null))}
        onConfirm={confirmCancel}
      >
        <label className="mt-3 block text-xs font-bold text-slate-700" htmlFor="desk-cancel-reason">
          Reason <span className="font-medium text-slate-400">(optional, shown to the traveller)</span>
        </label>
        <textarea
          id="desk-cancel-reason"
          rows={2}
          maxLength={500}
          className="mt-1 w-full rounded-lg border border-slate-200 px-2.5 py-2 text-[13px] outline-none focus:border-brand focus:ring-2 focus:ring-brand/15"
          placeholder="e.g. Meeting postponed"
          value={cancelReason}
          onChange={(e) => setCancelReason(e.target.value)}
          disabled={cancelling}
        />
      </ConfirmDialog>

      <TicketPreviewDrawer
        open={preview.open}
        ticketId={preview.ticketId}
        onClose={() => setPreview((p) => ({ ...p, open: false }))}
        blob={preview.blob}
        contentType={preview.type}
        filename={preview.name}
        title={preview.title}
      />
    </section>
  );
}
