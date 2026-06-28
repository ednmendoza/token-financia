import axios from "axios";

const BACKEND_URL = process.env.REACT_APP_BACKEND_URL;
export const API = `${BACKEND_URL}/api`;

export const http = axios.create({ baseURL: API });

export const fetchSummary = (days = 1) =>
  http.get(`/dashboard/summary`, { params: { days } }).then((r) => r.data);

export const fetchTimeseries = (days = 14) =>
  http.get(`/dashboard/timeseries`, { params: { days } }).then((r) => r.data);

export const fetchBreakdown = (dimension = "department", days = 7) =>
  http
    .get(`/dashboard/breakdown`, { params: { dimension, days } })
    .then((r) => r.data);

export const fetchModelMix = (days = 7) =>
  http.get(`/dashboard/model-mix`, { params: { days } }).then((r) => r.data);

export const fetchSourceMix = (days = 7) =>
  http.get(`/dashboard/source-mix`, { params: { days } }).then((r) => r.data);

export const fetchRecentEvents = (limit = 50, source) =>
  http
    .get(`/events/recent`, { params: { limit, ...(source ? { source } : {}) } })
    .then((r) => r.data);

export const fetchPricing = () => http.get(`/pricing`).then((r) => r.data);

export const ingestUsage = (payload) =>
  http.post(`/ingest/usage`, payload).then((r) => r.data);
