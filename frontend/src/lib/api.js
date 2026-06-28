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
export const updateBudget = (id, limit_usd) =>
  http.patch(`/budgets/${id}`, { limit_usd }).then((r) => r.data);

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
