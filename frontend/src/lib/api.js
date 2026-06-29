import axios from "axios";

const BACKEND_URL = process.env.REACT_APP_BACKEND_URL;
export const API = `${BACKEND_URL}/api`;

export const http = axios.create({ baseURL: API });

// --- Dashboard ---
export const fetchSummary = (days = 1) =>
  http.get(`/dashboard/summary`, { params: { days } }).then((r) => r.data);
export const fetchTimeseries = (days = 14) =>
  http.get(`/dashboard/timeseries`, { params: { days } }).then((r) => r.data);
export const fetchBreakdown = (dimension = "department", days = 7) =>
  http.get(`/dashboard/breakdown`, { params: { dimension, days } }).then((r) => r.data);
export const fetchModelMix = (days = 7) =>
  http.get(`/dashboard/model-mix`, { params: { days } }).then((r) => r.data);
export const fetchSourceMix = (days = 7) =>
  http.get(`/dashboard/source-mix`, { params: { days } }).then((r) => r.data);

// --- Events ---
export const fetchRecentEvents = (limit = 50, source) =>
  http
    .get(`/events/recent`, { params: { limit, ...(source ? { source } : {}) } })
    .then((r) => r.data);
export const fetchPricing = () => http.get(`/pricing`).then((r) => r.data);
export const ingestUsage = (payload) =>
  http.post(`/ingest/usage`, payload).then((r) => r.data);

// --- Realtime ---
export const fetchLive = (minutes = 10) =>
  http.get(`/realtime/live`, { params: { minutes } }).then((r) => r.data);
export const fetchLiveUsers = (minutes = 10, limit = 8) =>
  http.get(`/realtime/live-users`, { params: { minutes, limit } }).then((r) => r.data);
export const fetchLiveFeed = (limit = 12) =>
  http.get(`/realtime/feed`, { params: { limit } }).then((r) => r.data);
export const fetchSimulator = () =>
  http.get(`/realtime/simulator`).then((r) => r.data);
export const toggleSimulator = (enabled) =>
  http.post(`/realtime/simulator`, null, { params: { enabled } }).then((r) => r.data);

// --- Budgets ---
export const fetchBudgets = () => http.get(`/budgets`).then((r) => r.data);
export const fetchBudgetsByScope = (scope_type = "group", threshold = 0) =>
  http.get(`/budgets/by-scope`, { params: { scope_type, threshold } }).then((r) => r.data);
export const deriveBudgets = () => http.post(`/budgets/derive`).then((r) => r.data);
export const cascadeBudgets = () => http.post(`/budgets/cascade`).then((r) => r.data);
export const setOrgBudget = (limit_usd) => http.post(`/budgets/org`, { limit_usd }).then((r) => r.data);
export const updateBudget = (id, limit_usd) =>
  http.patch(`/budgets/${id}`, { limit_usd }).then((r) => r.data);

// --- Adoption ---
export const fetchAdoption = (days = 30) =>
  http.get(`/adoption/summary`, { params: { days } }).then((r) => r.data);

// --- Budget requests ---
export const fetchBudgetRequests = (status) =>
  http.get(`/budget-requests`, { params: status ? { status } : {} }).then((r) => r.data);
export const createBudgetRequest = (payload) =>
  http.post(`/budget-requests`, payload).then((r) => r.data);
export const decideBudgetRequest = (id, payload) =>
  http.post(`/budget-requests/${id}/decision`, payload).then((r) => r.data);

// --- Org ---
export const fetchManagers = () => http.get(`/org/managers`).then((r) => r.data);
export const fetchGroups = () => http.get(`/org/groups`).then((r) => r.data);

// --- Notifications ---
export const fetchNotifConfig = () => http.get(`/notifications/config`).then((r) => r.data);
export const saveNotifEmail = (payload) => http.post(`/notifications/email`, payload).then((r) => r.data);
export const saveNotifTeams = (payload) => http.post(`/notifications/teams`, payload).then((r) => r.data);
export const sendNotifTest = () => http.post(`/notifications/test`).then((r) => r.data);
export const sendNotifDigest = (channel) => http.post(`/notifications/digest`, null, { params: { channel } }).then((r) => r.data);

// --- OTEL raw audit ---
export const fetchOtelRaw = (limit = 25) => http.get(`/otel-raw`, { params: { limit } }).then((r) => r.data);

// --- Anthropic Admin integration ---
export const fetchAnthropicKeyStatus = () =>
  http.get(`/anthropic/key/status`).then((r) => r.data);
export const saveAnthropicKey = (admin_key) =>
  http.post(`/anthropic/key`, { admin_key }).then((r) => r.data);
export const testAnthropicKey = () =>
  http.post(`/anthropic/key/test`).then((r) => r.data);
export const clearAnthropicKey = () =>
  http.delete(`/anthropic/key`).then((r) => r.data);
export const runAnthropicSync = (start_date, end_date) =>
  http.post(`/anthropic/sync`, { start_date, end_date }).then((r) => r.data);
export const fetchAnthropicSyncs = (limit = 25) =>
  http.get(`/anthropic/syncs`, { params: { limit } }).then((r) => r.data);
export const fetchAnthropicSummary = (days = 30) =>
  http.get(`/anthropic/summary`, { params: { days } }).then((r) => r.data);

// --- Exports ---
export const downloadExport = async (path, defaultName) => {
  const resp = await http.get(path, { responseType: "blob" });
  const url = window.URL.createObjectURL(new Blob([resp.data]));
  const a = document.createElement("a");
  a.href = url;
  const cd = resp.headers["content-disposition"] || "";
  const m = /filename="?([^";]+)"?/.exec(cd);
  a.download = m ? m[1] : defaultName;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.URL.revokeObjectURL(url);
};

// --- Grip integration ---
export const fetchGripConfig = () => http.get(`/integrations/grip/config`).then((r) => r.data);
export const saveGripConfig = (payload) => http.post(`/integrations/grip/config`, payload).then((r) => r.data);
export const clearGripConfig = () => http.delete(`/integrations/grip/config`).then((r) => r.data);
export const testGrip = () => http.post(`/integrations/grip/test`).then((r) => r.data);
export const syncGripUsers = () => http.post(`/integrations/grip/sync-users`).then((r) => r.data);
export const pushGripUsage = () => http.post(`/integrations/grip/push-usage`).then((r) => r.data);

// --- Rippling integration ---
export const fetchRipplingConfig = () => http.get(`/integrations/rippling/config`).then((r) => r.data);
export const saveRipplingConfig = (payload) => http.post(`/integrations/rippling/config`, payload).then((r) => r.data);
export const clearRipplingConfig = () => http.delete(`/integrations/rippling/config`).then((r) => r.data);
export const testRippling = () => http.post(`/integrations/rippling/test`).then((r) => r.data);
export const syncRipplingWorkers = () => http.post(`/integrations/rippling/sync-workers`).then((r) => r.data);
export const uploadRipplingCsv = (file) => {
  const fd = new FormData();
  fd.append("file", file);
  return http.post(`/integrations/rippling/csv-import`, fd, {
    headers: { "Content-Type": "multipart/form-data" },
  }).then((r) => r.data);
};
