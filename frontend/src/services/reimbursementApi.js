import api from './api';

/** Must stay aligned with GET in backend `app/api/v1/admin/policy.py` (`/admin/city-groups/resolve`). */
export const ADMIN_CITY_GROUP_RESOLVE_PATH = 'admin/city-groups/resolve';

export const reimbursementApi = {
  me: () => api.get('me'),
  updateAutoApproveThreshold: (threshold) => api.patch('me/auto-approve-threshold', { threshold }),
  getDelegations: () => api.get('me/delegations'),
  myPolicyLimits: () => api.get('me/policy-limits'),
  createDelegation: (payload) => api.post('me/delegations', payload),
  deleteDelegation: (id) => api.delete(`me/delegations/${id}`),
  bookingTripsMy: (params) => api.get('booking/trips/my', { params }),
  travelRequestsMy: () => api.get('travel-requests/my'),
  // The travel agent's messages an admin sent the signed-in person about their own trips, waiting
  // for their reply (the pop-up: components/travel/TravellerMessagesPopup), and replying.
  travellerMessages: () => api.get('traveller-messages', { suppressErrorToast: true }),
  travellerReply: (shareId, payload) =>
    api.post(`traveller-messages/${shareId}/reply`, payload, { suppressErrorToast: true }),
  travellerMessageFileBlob: (shareId, fileId) =>
    api.get(`traveller-messages/${shareId}/files/${fileId}`, { responseType: 'blob' }),
  // The traveller's ID on a travel request: upload a copy (returns its ref), last time's details
  // to fill the form, and a request's copy to view.
  uploadTravelIdProof: (formData) =>
    api.post('travel-requests/id-proof', formData, { headers: { 'Content-Type': 'multipart/form-data' }, suppressErrorToast: true }),
  lastTravelIdProof: () => api.get('travel-requests/id-proof/last'),
  // A ticket the employee booked themselves, attached to a self-booked request before it's raised.
  // An approved self-booked trip: upload one leg's ticket (saved and read for the employee to
  // check), then submit every leg's checked details together, which books the trip.
  uploadSelfTicket: (requestId, formData) =>
    api.post(`travel-requests/${requestId}/self-tickets/upload`, formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      suppressErrorToast: true,
    }),
  // `claimFares`: a travel claim for the fares is created and submitted too (response.claim).
  submitSelfTickets: (requestId, tickets, claimFares = false) =>
    api.post(`travel-requests/${requestId}/self-tickets`, { tickets, claim_fares: claimFares }, { suppressErrorToast: true }),
  travelIdProofBlob: (requestId) => api.get(`travel-requests/${requestId}/id-proof`, { responseType: 'blob' }),
  // The traveller profile: meal preference + ID, asked for after the first sign-in, changeable on
  // My profile. Upload the ID copy first (returns its ref), then save; the saved copy to view.
  uploadMyIdProof: (formData) =>
    api.post('me/id-proof', formData, { headers: { 'Content-Type': 'multipart/form-data' }, suppressErrorToast: true }),
  saveTravellerProfile: (payload) => api.put('me/traveller-profile', payload, { suppressErrorToast: true }),
  // "Skip for now" on the travel details screen after the first sign-in (added later on My profile).
  skipTravellerProfile: () => api.post('me/traveller-profile/skip', {}, { suppressErrorToast: true }),
  myIdProofBlob: () => api.get('me/id-proof', { responseType: 'blob' }),
  // Bank details for claims' payments: needed to submit any claim, saved for next time, changeable
  // on My profile. Upload the cheque / passbook copy first (returns its ref), then save.
  myBankDetails: () => api.get('me/bank-details', { suppressErrorToast: true }),
  saveMyBankDetails: (payload) => api.put('me/bank-details', payload, { suppressErrorToast: true }),
  uploadMyBankProof: (formData) =>
    api.post('me/bank-details/proof', formData, { headers: { 'Content-Type': 'multipart/form-data' }, suppressErrorToast: true }),
  myBankProofBlob: () => api.get('me/bank-details/proof', { responseType: 'blob' }),
  // The account a claim is paid to: in full for the employee and Finance, bank + last 4 digits otherwise.
  claimBankDetails: (claimId) => api.get(`claims/${claimId}/bank-details`, { suppressErrorToast: true }),
  claimBankProofBlob: (claimId) => api.get(`claims/${claimId}/bank-details/proof`, { responseType: 'blob' }),
  // A welcome tour was finished or skipped; answers with the new pending_tours / available_tours.
  recordTour: (tour, outcome) => api.post(`me/tours/${tour}`, { outcome }, { suppressErrorToast: true }),
  travelRequestsManagerPending: () => api.get('travel-requests/manager/pending'),
  travelRequestsTeamCalendar: () => api.get('travel-requests/manager/team-calendar'),
  travelRequestsCreate: (payload, config) => api.post('travel-requests', payload, config),
  travelRequestsCreateWithException: (payload, config) =>
    api.post('travel-requests/request-with-exception', payload, config),
  travelRequestDelete: (id) => api.delete(`travel-requests/${id}`),
  // Travel Desk: cancel a booked trip that hasn't started (an optional reason goes to the traveller).
  travelDeskCancel: (id, reason) => api.post(`travel-requests/${id}/desk-cancel`, { reason: reason || null }, { suppressErrorToast: true }),
  travelEntitlementNote: () => api.get('travel-requests/entitlement-note'),
  travelOptions: () => api.get('travel-requests/options'),
  // Real flight/train/bus options for one leg, found with Google by Gemini (in-policy classes only).
  travelSearchOptions: (payload) => api.post('travel-requests/options/search', payload, { suppressErrorToast: true }),
  travelCityExpenseLimits: (city, travelDate) =>
    api.get('travel-requests/expense-limits', { params: { city, travel_date: travelDate || undefined } }),
  travelCitySuggestions: (q, limit) =>
    api.get('travel-requests/city-suggestions', { params: { q, limit } }),
  travelDeskQueue: () => api.get('travel-requests/desk'),
  travelDeskAll: (params) => api.get('travel-requests/desk/all', { params }),
  travelApprove: (id, payload) => api.post(`travel-requests/${id}/approve`, payload ?? {}),
  travelReject: (id, payload) => api.post(`travel-requests/${id}/reject`, payload),
  travelRequestApprovalChain: (id) => api.get(`travel-requests/${id}/approval-chain`),
  travelUploadTicket: (id, formData) =>
    api.post(`travel-requests/${id}/upload-ticket`, formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    }),
  travelTicketDetails: (ticketId) => api.get(`travel-requests/tickets/${ticketId}`),
  travelTicketFileBlob: (ticketId) =>
    api.get(`travel-requests/tickets/${ticketId}/file`, { responseType: 'blob' }),
  // Reads a ticket before it's uploaded (PNR, provider, route check). Stores nothing.
  travelReadTicket: (id, formData) =>
    api.post(`travel-requests/${id}/read-ticket`, formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    }),
  travelUploadSupportingDocument: (id, formData) =>
    api.post(`travel-requests/${id}/supporting-documents`, formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    }),
  // Travel Desk: remove an additional document added by mistake.
  travelRemoveSupportingDocument: (documentId) => api.delete(`travel-requests/supporting-documents/${documentId}`, { suppressErrorToast: true }),
  travelSupportingDocumentBlob: (documentId) =>
    api.get(`travel-requests/supporting-documents/${documentId}/file`, { responseType: 'blob' }),
  // Emails that travel agent (mode FLIGHT / TRAIN) a one-time /book/{token} link for their legs;
  // same call for a first send and a resend (a resend replaces that agent's previous link).
  sendRequestToAgent: (id, mode) => api.post(`travel-requests/${id}/send-to-agent`, null, { params: { mode } }),
  // { configured, flight, train }: which agents have an email in Company Profile.
  travelAgentEmailConfigured: () => api.get('travel-requests/agent-email-configured'),
  // Trip changes: the traveller asks to change the legs of an approved or booked trip; the change
  // goes through the Travel requests approval route (travel_change_service).
  travelChangeForm: (id) => api.get(`travel-requests/${id}/change-form`, { suppressErrorToast: true }),
  travelSubmitChange: (id, payload) => api.post(`travel-requests/${id}/changes`, payload, { suppressErrorToast: true }),
  travelTripChanges: (id) => api.get(`travel-requests/${id}/changes`),
  travelWithdrawChange: (changeId) => api.post(`travel-requests/changes/${changeId}/withdraw`, {}, { suppressErrorToast: true }),
  travelChangesPending: () => api.get('travel-requests/changes/pending'),
  // Report an issue with a trip already (partly) travelled: IT Admin reopens it for one change or replies.
  travelReportIssue: (id, payload) => api.post(`travel-requests/${id}/issues`, payload, { suppressErrorToast: true }),
  travelApproveChange: (changeId, payload) => api.post(`travel-requests/changes/${changeId}/approve`, payload ?? {}),
  travelRejectChange: (changeId, payload) => api.post(`travel-requests/changes/${changeId}/reject`, payload),
  // The old tickets an approved change left to cancel or reschedule (travel_ticket_task_service):
  // company tickets by the Travel Desk (for the agent, or bus tickets), the traveller's own by them.
  // Each form posts FormData: cancel {charges, note}; reschedule {outcome, file, pnr_or_booking_ref,
  // provider, ticket_amount, charges, note}; own {charges, receipt, claim, ...}.
  travelDeskCancelTicket: (id, taskId, formData) =>
    api.post(`travel-requests/${id}/tasks/${taskId}/cancel`, formData, { suppressErrorToast: true }),
  travelDeskRescheduleTicket: (id, taskId, formData) =>
    api.post(`travel-requests/${id}/tasks/${taskId}/reschedule`, formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      suppressErrorToast: true,
    }),
  readOwnNewTicket: (id, taskId, formData) =>
    api.post(`travel-requests/${id}/self-tasks/${taskId}/read-ticket`, formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      suppressErrorToast: true,
    }),
  cancelOwnTicket: (id, taskId, formData) =>
    api.post(`travel-requests/${id}/self-tasks/${taskId}/cancel`, formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      suppressErrorToast: true,
    }),
  rescheduleOwnTicket: (id, taskId, formData) =>
    api.post(`travel-requests/${id}/self-tasks/${taskId}/reschedule`, formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      suppressErrorToast: true,
    }),

  invoices: (params) => api.get('invoices', { params }),
  // `config` takes extra axios options, e.g. onUploadProgress for a progress bar.
  uploadInvoice: (formData, config = {}) =>
    api.post('invoices/upload', formData, {
      ...config,
      headers: { 'Content-Type': 'multipart/form-data' },
    }),
  invoiceExtraction: (invoiceId) => api.get(`invoices/${invoiceId}/extraction`),
  invoiceFileBlob: (invoiceId) => api.get(`invoices/${invoiceId}/file`, { responseType: 'blob' }),
  updateInvoiceFields: (invoiceId, payload) => api.put(`invoices/${invoiceId}/fields`, payload),
  releaseInvoiceFromDraft: (invoiceId) => api.delete(`invoices/${invoiceId}/claim-link`),
  deleteInvoice: (invoiceId) => api.delete(`invoices/${invoiceId}`),
  validateGstin: (gstin) => api.post('invoices/validate-gstin', { gstin }),
  saveClaimDraft: (payload) => api.post('claims/draft', payload),
  // What the signed-in employee is paid per km in their own car / on a two-wheeler on that day.
  vehicleRates: (travelDate) => api.get('claims/vehicle-rates', { params: { travel_date: travelDate } }),
  deleteClaim: (claimId) => api.delete(`claims/${claimId}`),
  policyCheck: (claimId) => api.get(`claims/${claimId}/policy-check`),
  // payload: { exceptions: [{ exception_type, category_name, reason }] } — one reason per flagged expense
  submitClaim: (claimId, payload) => api.post(`claims/${claimId}/submit`, payload ?? { exceptions: [] }),
  claims: (params) => api.get('claims', { params }),
  claimDetail: (claimId) => api.get(`claims/${claimId}`),
  claimRelocationEvidenceBlob: (claimId) =>
    api.get(`claims/${claimId}/relocation-evidence`, { responseType: 'blob' }),
  // One PDF on the letterhead: the claim summary (a row per invoice), then every bill as uploaded.
  claimSummaryPdfBlob: (claimId, config = {}) => api.get(`claims/${claimId}/summary-pdf`, { responseType: 'blob', ...config }),

  // Relocation approvals (New Claim → Relocation Claim; approvers in Pending Approvals)
  relocationMine: () => api.get('relocation/mine'),
  createRelocationRequest: (payload) => api.post('relocation/requests', payload),
  uploadRelocationPriorApproval: (formData) =>
    api.post('relocation/prior-approvals', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    }),
  relocationPending: () => api.get('relocation/pending'),
  approveRelocation: (requestId, payload) => api.post(`relocation/requests/${requestId}/approve`, payload ?? {}),
  rejectRelocation: (requestId, payload) => api.post(`relocation/requests/${requestId}/reject`, payload),
  relocationEvidenceBlob: (requestId) =>
    api.get(`relocation/requests/${requestId}/evidence`, { responseType: 'blob' }),
  claimTimeline: (claimId) => api.get(`claims/${claimId}/timeline`),
  pendingApprovals: () => api.get('claims/pending-approvals'),
  approvalChain: (claimId) => api.get(`claims/${claimId}/approval-chain`),
  /** Many claims' approval chains at once, as { [claimId]: chain } — one request per 100 claims
   * instead of one per claim. A claim that couldn't be loaded is simply missing. */
  approvalChains: async (claimIds) => {
    const ids = [...new Set(claimIds)];
    const chunks = [];
    for (let i = 0; i < ids.length; i += 100) chunks.push(ids.slice(i, i + 100));
    const parts = await Promise.all(
      chunks.map((chunk) =>
        api
          .get('claims/batch/approval-chains', { params: { ids: chunk.join(',') } })
          .then((res) => res.data || {})
          .catch(() => ({})),
      ),
    );
    return Object.assign({}, ...parts);
  },
  approveClaim: (claimId, payload) => api.post(`claims/${claimId}/approve`, payload ?? {}),
  sendBackClaim: (claimId, payload) => api.post(`claims/${claimId}/send-back`, payload),
  rejectClaim: (claimId, payload) => api.post(`claims/${claimId}/reject`, payload),
  modifyClaimAmount: (claimId, payload) => api.post(`claims/${claimId}/modify-amount`, payload),
  recordClaimPayment: (claimId, payload) => api.post(`claims/${claimId}/payment`, payload),
  teamClaims: () => api.get('claims/team'),
  teamSpend: () => api.get('claims/team/spend'),
  // Whole organisation's sent claims, slimmed for Team Spend (view_reports only).
  organisationSpend: () => api.get('claims/organisation/spend'),
  managerAnalytics: () => api.get('reports/manager/team-spend'),

  gstSummary: (params) => api.get('finance/gst-summary', { params }),
  // Departments, invoice categories and levels for the report filters (anyone who can view reports).
  reportFilterOptions: () => api.get('finance/filter-options'),
  spendByCategory: (params) => api.get('finance/spend-by-category', { params }),
  policyViolations: (params) => api.get('reports/policy-violations', { params }),
  exportGstr2b: (params) =>
    api.get('finance/gstr2b/export', { params: { ...params, format: 'csv' }, responseType: 'blob' }),
  erpPost: (payload) => api.post('finance/erp/post', payload),
  erpLedger: (params) => api.get('finance/erp-ledger', { params }),
  grantAdvance: (payload) => api.post('advances/grant', payload),
  updateAdvance: (advanceId, payload) => api.put(`advances/${advanceId}`, payload),
  listAdvances: (params) => api.get('advances', { params }),
  listArchivedAdvances: () => api.get('advances/archived'),
  outstandingAdvanceFor: (employeeUserId) => api.get(`advances/outstanding/${employeeUserId}`),
  settleAdvance: (employeeUserId, payload) => api.post(`advances/settle/${employeeUserId}`, payload),
  reportRun: (reportType, params) => api.get(`reports/${reportType}`, { params }),
  reportExportCsv: (reportType, params) =>
    api.get(`reports/${reportType}/export`, { params: { ...params, format: 'csv' }, responseType: 'blob' }),
  reportExportXlsx: (reportType, params) =>
    api.get(`reports/${reportType}/export`, { params: { ...params, format: 'xlsx' }, responseType: 'blob' }),
  reportExportPdf: (reportType, params) =>
    api.get(`reports/${reportType}/export`, { params: { ...params, format: 'pdf' }, responseType: 'blob' }),
  reportSchedules: () => api.get('reports/schedule'),
  createReportSchedule: (payload) => api.post('reports/schedule', payload),
  setReportScheduleActive: (id, isActive) => api.put(`reports/schedule/${id}/active`, { is_active: isActive }),
  deleteReportSchedule: (id) => api.delete(`reports/schedule/${id}`),
  exceptionRequestsLog: (params) => api.get('reports/exception-requests', { params }),

  getException: (id) => api.get(`exceptions/${id}`),
  decideException: (id, payload) => api.post(`exceptions/${id}/approve`, payload),
  // A claim's exceptions, one decision each: { decisions: [{ item_id, decision: ACCEPT|REJECT|SEND_BACK, comment }] }
  decideExceptionItems: (id, payload) => api.post(`exceptions/${id}/decide-items`, payload),
  workflowConfig: () => api.get('workflow/config'),
  companyProfile: () => api.get('admin/company-profile'),
  resolveCityGroup: (cityName, travelDate) =>
    api.get(ADMIN_CITY_GROUP_RESOLVE_PATH, { params: { city_name: cityName, travel_date: travelDate } }),
  updateWorkflowConfig: (payload) => api.put('workflow/config', payload),
  notificationTemplates: () => api.get('notifications/templates'),
  updateNotificationTemplate: (id, payload) => api.put(`notifications/templates/${id}`, payload),
  notifications: (params) => api.get('notifications', { params }),
  notificationsUnreadCount: () => api.get('notifications/unread-count'),
  markNotificationRead: (id) => api.post(`notifications/${id}/read`),
  markAllNotificationsRead: () => api.post('notifications/read-all'),
};
