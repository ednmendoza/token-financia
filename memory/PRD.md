# AI Token Monitor — PRD

## Original problem statement
> I need an AI Token monitoring dashboard. The dashboard, should have the Claude / Anthropic daily utilization for Department, group, manager, individual. I also need a separate resource for Token ingestion by API or reported using OTEL from Claude. I also need a page to allow for user to install the claude token usage target for OTEL. Review this page. https://code.claude.com/docs/en/monitoring-usage

## User-confirmed choices
- Data ingestion: BOTH direct API + OTEL receiver
- Auth: NONE (open internal tool)
- Seed demo organisation hierarchy: YES
- Currency: USD via Anthropic list pricing per model
- OTEL setup page: guide + config generator (shell + settings.json)

## Personas
- **Engineering Manager** — needs daily / weekly Claude spend per team for budget conversations.
- **Department Lead** — needs roll-up across all teams to forecast monthly cost.
- **Individual developer** — confirms their own usage and copies an OTEL config to install locally.
- **Platform admin** — bootstraps OTEL on every developer machine via managed settings.

## Static core requirements
1. Daily utilisation visible by Department / Group / Manager / Individual.
2. Two ingestion paths: direct REST API and OTLP-style receiver mapping `claude_code.token.usage` + `claude_code.cost.usage`.
3. Install page documenting & generating the OTEL config per https://code.claude.com/docs/en/monitoring-usage.
4. Cost displayed in USD using Anthropic per-model pricing (Opus / Sonnet / Haiku).
5. Recent ingestion feed showing API vs OTEL sourced events.

## Architecture
- **Backend**: FastAPI on port 8001 with `/api` prefix. MongoDB (motor) for org & usage_events. Mongo aggregation pipelines for KPI / time-series / breakdown / model-mix / source-mix.
- **Frontend**: React 19 + React Router 7 + Recharts + Tailwind + Shadcn/UI on port 3000. Swiss & High-Contrast theme (Chivo + IBM Plex Sans + JetBrains Mono).
- **Seed**: 4 departments × 2-3 groups × ~5 users with 30 days of randomised usage events on first startup.

## Implemented (2026-02-XX, initial MVP)
- Dashboard page with 4 KPIs, stacked area time-series, model spend distribution, drill-down table (toggle: department / group / manager / individual) and 4 range options (1d / 7d / 14d / 30d).
- Ingestion page with API + OTEL snippets, copy-to-clipboard, live test POST button, live recent-events feed (auto-refresh 30s) and source filter (ALL/API/OTEL).
- OTEL Setup page with 4-step guide + live config generator (endpoint / protocol / exporter / headers / department / team) producing shell or `settings.json` formats with copy + download.
- Backend endpoints: `/api/dashboard/{summary,timeseries,breakdown,model-mix,source-mix}`, `/api/org/{departments,groups,managers,users}`, `/api/ingest/{usage,otel}`, `/api/events/recent`, `/api/pricing`, `/api/admin/reseed`.
- Sidebar nav with Reseed demo button.

## Prioritised backlog
- **P1** — Alerting rules (daily budget per department, % over 7-day avg, anomaly highlight in drill-down).
- **P1** — Real native OTLP/HTTP-protobuf receiver compatible with the OpenTelemetry SDK directly (currently uses a simplified JSON-shaped payload).
- **P2** — Per-user detail drawer with session history.
- **P2** — CSV export of any table.
- **P2** — Cost forecasting based on current trajectory.
- **P2** — Auth (JWT or Emergent Google) so cost data isn't world-readable on a public URL.
