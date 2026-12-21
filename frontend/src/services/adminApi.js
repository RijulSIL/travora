import api from './api';

/** An admin edit as multipart: the request as JSON, the reason, and the proof if there is one. */
function editForm(data, reason, proof) {
  const form = new FormData();
  form.append('data', JSON.stringify(data));
  form.append('reason', reason);
  if (proof) form.append('proof', proof);
  return form;
}

export const adminApi = {
  dashboardStats: () => api.get('/admin/dashboard/stats'),
  users: (params) => api.get('/admin/users', { params }),
  getReportingManagers: () => api.get('/admin/reporting-managers'),
  createUser: (payload) => api.post('/admin/users/create', payload),
  bulkImportUsers: (formData) =>
    api.post('/admin/users/bulk-import', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    }),
  changeUserRole: (userId, role) => api.put(`/admin/users/${userId}/role`, { role }),
  deactivateUser: (userId) => api.delete(`/admin/users/${userId}`),
  // Removes someone for good (anonymised instead when records still point at them).
  deleteUser: (userId) => api.post(`/admin/users/${userId}/delete`),
  reactivateUser: (userId, payload) => api.post(`/admin/users/${userId}/reactivate`, payload),
  updateUser: (userId, payload) => api.put(`/admin/users/${userId}`, payload),
  // Send the welcome email again (only while they're still on the temporary password).
  resendWelcomeEmail: (userId) => api.post(`/admin/users/${userId}/welcome-email`),
  // One shared welcome email for many: to the admin, with them in Bcc (welcome_service).
  sendBulkWelcomeEmail: (userIds, toEmail) =>
    api.post('/admin/users/bulk-welcome-email', { user_ids: userIds, to_email: toEmail || null }, { suppressErrorToast: true }),
  // Who reports to a manager, and what's waiting on them at the manager step.
  userTeam: (userId) => api.get(`/admin/users/${userId}/team`),
  // Turn Manager on for someone and put these people under them (CSV import's one-click fix).
  addToUserTeam: (userId, employeeIds) => api.post(`/admin/users/${userId}/team/add`, { employee_ids: employeeIds }),
  moveUserTeam: (userId, newManagerEmployeeId) =>
    api.post(`/admin/users/${userId}/team/move`, { new_manager_employee_id: newManagerEmployeeId }),
  impactLevels: (params) => api.get('/admin/impact-levels', { params }),
  createImpactLevel: (payload) => api.post('/admin/impact-levels', payload),
  updateImpactLevel: (id, payload) => api.put(`/admin/impact-levels/${id}`, payload),
  deprecateImpactLevel: (id) => api.delete(`/admin/impact-levels/${id}`),
  cityGroupTiers: () => api.get('/admin/city-group-tiers'),
  createCityGroupTier: (payload) => api.post('/admin/city-group-tiers', payload),
  updateCityGroupTier: (id, payload) => api.put(`/admin/city-group-tiers/${id}`, payload),
  deprecateCityGroupTier: (id) => api.delete(`/admin/city-group-tiers/${id}`),
  // Its cities leave it today and fall into the default group; see remove_city_group_tier.
  removeCityGroupTier: (id) => api.post(`/admin/city-group-tiers/${id}/remove`),
  cityGroups: () => api.get('/admin/city-groups'),
  createCityGroup: (payload) => api.post('/admin/city-groups', payload),
  updateCityGroup: (id, payload) => api.put(`/admin/city-groups/${id}`, payload),
  deleteCityGroup: (id) => api.delete(`/admin/city-groups/${id}`),
  travelOptions: (params) => api.get('/admin/travel-options', { params }),
  createTravelOption: (payload) => api.post('/admin/travel-options', payload),
  updateTravelOption: (id, payload) => api.put(`/admin/travel-options/${id}`, payload),
  projectRecipients: (projectCode) => api.get('/admin/travel-options/project-recipients', { params: { project_code: projectCode } }),
  createProjectRecipient: (payload) => api.post('/admin/travel-options/project-recipients', payload),
  updateProjectRecipient: (id, payload) => api.put(`/admin/travel-options/project-recipients/${id}`, payload),
  deleteProjectRecipient: (id) => api.delete(`/admin/travel-options/project-recipients/${id}`),
  expenseLimits: (params) => api.get('/admin/expense-limits', { params }),
  exportExpenseLimits: (policyVersionId) =>
    api.get('/admin/expense-limits/export', { params: { policy_version_id: policyVersionId }, responseType: 'blob' }),
  createExpenseLimit: (payload) => api.post('/admin/expense-limits', payload),
  updateExpenseLimit: (id, payload) => api.put(`/admin/expense-limits/${id}`, payload),
  deleteExpenseLimit: (id) => api.delete(`/admin/expense-limits/${id}`),
  policyVersions: () => api.get('/admin/policy-versions'),
  createPolicyVersion: (payload) => api.post('/admin/policy-versions', payload),
  submitPolicyVersion: (id) => api.post(`/admin/policy-versions/${id}/submit`),
  approvePolicyVersion: (id) => api.post(`/admin/policy-versions/${id}/approve`),
  rejectPolicyVersion: (id, reason) => api.post(`/admin/policy-versions/${id}/reject`, { reason }),
  diffPolicyVersions: (v1, v2) => api.get('/admin/policy-versions/diff', { params: { v1, v2 } }),
  policyApprovalChain: (id) => api.get(`/admin/policy-versions/${id}/approval-chain`),
  policyVersionsAwaitingMe: () => api.get('/admin/policy-versions/awaiting-me'),
  schedulePolicyVersion: (id, effectiveFrom) => api.put(`/admin/policy-versions/${id}/schedule`, { effective_from: effectiveFrom }),
  expenseCategories: (params) => api.get('/admin/expense-categories', { params }),
  createExpenseCategory: (payload) => api.post('/admin/expense-categories', payload),
  updateExpenseCategory: (id, payload) => api.put(`/admin/expense-categories/${id}`, payload),
  deactivateExpenseCategory: (id) => api.delete(`/admin/expense-categories/${id}`),
  blacklistCheck: (payload) => api.post('/admin/expense-categories/blacklist-check', payload),
  companyProfile: () => api.get('/admin/company-profile'),
  updateCompanyProfile: (payload) => api.put('/admin/company-profile', payload),
  // The switch for advances on the Company Profile page: { enabled }.
  advancesConfig: () => api.get('/admin/company-profile/advances'),
  updateAdvancesConfig: (payload) => api.put('/admin/company-profile/advances', payload),
  auditLogs: (params) => api.get('/audit/logs', { params }),
  auditLogsExport: (params) => api.get('/audit/logs/export', { params, responseType: 'blob' }),
  auditLogsPage: (params) => api.get('/audit/logs/page', { params }),
  auditOverview: () => api.get('/audit/overview'),
  notificationTemplates: () => api.get('/notifications/templates'),
  updateNotificationTemplate: (id, payload) => api.put(`/notifications/templates/${id}`, payload),
  workflowConfig: () => api.get('/workflow/config'),
  updateWorkflowConfig: (config) => api.put('/workflow/config', { config }),
  departmentHeadCandidates: () => api.get('/workflow/department-head-candidates'),
  // Admin override of stuck approvals (Stuck items page; override_approvals permission).
  overrideItems: () => api.get('/admin/overrides'),
  overrideItem: (kind, id) => api.get(`/admin/overrides/${kind}/${id}`),
  // Everything about the item, as its approvers see it (the trip / claim / move).
  overrideDetails: (kind, id) => api.get(`/admin/overrides/${kind}/${id}/details`),
  overrideAct: (kind, id, payload) => api.post(`/admin/overrides/${kind}/${id}`, payload),
  // Every travel request and relocation request, for All Requests (override_approvals permission).
  allRequests: () => api.get('/admin/requests'),
  // A trip issue the traveller reported: reopen the trip for one change (optional note), or close it with a reply.
  reopenTripIssue: (issueId, note) => api.post(`/admin/trip-issues/${issueId}/reopen`, { note: note || null }, { suppressErrorToast: true }),
  closeTripIssue: (issueId, reply) => api.post(`/admin/trip-issues/${issueId}/close`, { reply }, { suppressErrorToast: true }),
  // Delete a claim that isn't paid, for good (a claim's page; delete_claims permission).
  deleteClaim: (id, reason) => api.post(`/admin/claims/${id}/delete`, { reason }),
  // Delete a travel request for good (All Requests → a trip; delete_travel_requests permission).
  deleteTravelRequest: (id, reason) => api.post(`/admin/travel-requests/${id}/delete`, { reason }, { suppressErrorToast: true }),
  // IT admin edits of someone's travel request (until it's booked) or claim (until it's paid):
  // edit_requests permission. Saving sends the whole request as JSON, a reason and an optional
  // proof (an image or PDF); it stays approved and nobody is emailed (admin_edit_service).
  travelEditForm: (id) => api.get(`/admin/request-edits/travel/${id}`, { suppressErrorToast: true }),
  editTravelRequest: (id, data, reason, proof) =>
    api.post(`/admin/request-edits/travel/${id}`, editForm(data, reason, proof), {
      headers: { 'Content-Type': 'multipart/form-data' },
      suppressErrorToast: true,
    }),
  // Flights for a leg being edited, in the classes the traveller may book.
  travelEditSearch: (id, payload) =>
    api.post(`/admin/request-edits/travel/${id}/search-options`, payload, { suppressErrorToast: true }),
  claimEditForm: (id) => api.get(`/admin/request-edits/claims/${id}`, { suppressErrorToast: true }),
  editClaim: (id, data, reason, proof) =>
    api.post(`/admin/request-edits/claims/${id}`, editForm(data, reason, proof), {
      headers: { 'Content-Type': 'multipart/form-data' },
      suppressErrorToast: true,
    }),
  // The proof attached to an edit (for whoever can edit, or read the audit log).
  adminEditProof: (editId) => api.get(`/admin/request-edits/${editId}/proof`, { responseType: 'blob' }),
  holidays: () => api.get('/admin/holidays'),
  createHoliday: (payload) => api.post('/admin/holidays', payload),
  updateHoliday: (id, payload) => api.put(`/admin/holidays/${id}`, payload),
  deleteHoliday: (id) => api.delete(`/admin/holidays/${id}`),
  budgetConfig: () => api.get('/admin/budgets/config'),
  updateBudgetConfig: (payload) => api.put('/admin/budgets/config', payload),
  budgetOptions: () => api.get('/admin/budgets/options'),
  departmentBudgets: () => api.get('/admin/budgets/departments'),
  upsertDepartmentBudget: (payload) => api.post('/admin/budgets/departments', payload),
  deleteDepartmentBudget: (id) => api.delete(`/admin/budgets/departments/${id}`),
  managerBudgets: () => api.get('/admin/budgets/managers'),
  upsertManagerBudget: (payload) => api.post('/admin/budgets/managers', payload),
  deleteManagerBudget: (id) => api.delete(`/admin/budgets/managers/${id}`),
  delegationConfig: () => api.get('/admin/delegation-config'),
  updateDelegationConfig: (payload) => api.put('/admin/delegation-config', payload),
  permissionMatrix: () => api.get('/admin/permission-matrix'),
  updatePermissionMatrix: (config) => api.put('/admin/permission-matrix', { config }),
};
