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

## Implemented (2026-02 v9 — org cap + cascade + adoption + realtime/API split)
- **Org-wide monthly cap (top-down)**: new scope_type `org`. `POST /api/budgets/org` sets the admin-authorised total; `POST /api/budgets/cascade` redistributes it per active user across **department → group → manager → user** (sets `source=cascaded`, while bottom-up `derive` remains for history-anchored allocation).
- **Real-time vs API spend split on every budget**: `/api/budgets/by-scope` now returns `spent_otel_usd` (real-time) + `spent_api_usd` (Anthropic Admin daily pull, ~24h lagged) for every row including the `org` aggregate. Header KPI shows both inline.
- **Adoption inventory** card on /budgets and `GET /api/adoption/summary?days=N` — counts users with OTEL-only / API-only / Both channels / Silent, plus Anthropic workspaces seen. Verified: 54 users active, 3 OTEL-only, 51 Both, 0 Silent. Carries an explicit lag note so admins know Anthropic Admin is one day late and OTEL is the real-time source of truth.
- **Budget rebalancing semantics**: because spend is summed at each parent scope, one user going over while another sits under is naturally absorbed at department level — the user's $20K Engineering example now visibly works through the Org → Department → User cascade.
- New buttons on /budgets header: **Cascade top-down** + **Re-derive from history**, side-by-side, so admins can flip between top-down org allocation and bottom-up history-based budgets at will.

## Implemented (2026-02 v8 — daily digest mode)
- **OTEL raw audit staging**: every payload that hits `/v1/ingest` (JSON) or `/v1/metrics` (OTLP protobuf) is now persisted to `otel_raw` collection BEFORE parsing — full body, byte count, protocol, received_at — and updated post-parse with `parsed_event_ids` + summary counts. Both responses now include `raw_audit_id`. New endpoints: `GET /api/otel-raw?limit=N`, `GET /api/otel-raw/{id}`. Verified: 226-byte JSON payload audited with `parsed:1`.
- **Hierarchical Anthropic-sourced budgets** (`B + C` model):
  - Group budgets auto-derive monthly from last-30-day Anthropic cost × 1.2 (`source=auto_history`). When the Anthropic Admin sync sees a matching workspace cap, the group's `source` flips to `anthropic_workspace`.
  - Department budgets roll up to Σ group budgets (`source=rolled_up`).
  - Manager budgets = Σ group budgets where `group.manager_id == manager.id`.
  - User budgets = group_budget / user_count_in_group.
  - New endpoints: `POST /api/budgets/derive`, `GET /api/budgets/by-scope?scope_type=department|group|manager|user&threshold=N`.
- **Budgets page — threshold-only by default**:
  - Scope tabs (Department / Group / Manager / User) drive which level is rendered.
  - Threshold slider (0–100%, step 5, default 80%) + "Show all" toggle: only budgets ≥ threshold render by default.
  - "Re-derive" button calls `/api/budgets/derive` on demand.
  - Verified: 20 user-level budgets at ≥80% (auto-derived from per-user share).
- **Approval notifications (email + Microsoft Teams)**:
  - `POST/GET /api/notifications/{email,teams}` config endpoints + `POST /api/notifications/test`.
  - Email via **Resend** API (Bearer key, From, To list). HTML body lists Group / Manager / Current / Requested / Reason.
  - Teams via **Incoming Webhook URL** — sends an Office365 MessageCard with the same facts table.
  - `_send_notifications` is fire-and-forget; auto-invoked on budget request create AND decide. Decision emails remind admins to also raise the Anthropic Console workspace spend limit (since Anthropic has no public API for that).
  - New `NotificationsCard` on /integrations page with Email + Teams sub-cards, Send test button.

## Implemented (2026-02 v6 — fleet collector recipe)
- **Downloadable `otel-collector.yaml`** on the OTEL Setup page. A new third format tab (`COLLECTOR.YAML`, data-testid `otel-format-collector`) lives alongside `.sh / bashrc` and `settings.json`. The same generator inputs (endpoint / headers / department / team) drive a complete OpenTelemetry Collector config that:
  - Listens for OTLP on `:4317` (gRPC) and `:4318` (HTTP).
  - Stamps every metric with the user's `department` / `team.id` via the `resource` processor and applies `memory_limiter` + `batch`.
  - Exports to `otlphttp/token_monitor` pointing at the receiver base (strips `/v1/metrics|ingest` if pasted). Auth headers from the form are translated into YAML.
  - Includes commented placeholder exporters for Datadog / Prometheus / debug so a single collector replica fans out to multiple backends.
  - Wires metrics + logs pipelines and a `health_check` extension on `:13133`.
- New "★ FLEET DEPLOYMENT" callout under the architecture diagram tells admins exactly when to switch to the collector format.
- Download saves as `otel-collector.yaml` (mime `application/x-yaml`); copy button works on every format.

## Implemented (2026-02 v5 — OTLP/protobuf + API source visibility + Grip + Rippling)
- **Real OTLP/HTTP+protobuf receiver** at the dedicated OTEL target (`POST /v1/metrics`, proxied as `/api/otel-receiver/v1/metrics`). Uses `opentelemetry-proto`; parses `ExportMetricsServiceRequest`, walks resource_metrics → scope_metrics → metrics → data_points, maps Claude Code's `claude_code.token.usage` (type: input/output/cacheRead/cacheCreation) and `claude_code.cost.usage` directly into `usage_events` with `source=OTEL`, `received_by=otel-target:8002/protobuf`. JSON envelope (`/v1/ingest`) kept for testing. Service root advertises both protocols.
- **AI Token utilization rebrand**: page H1 renamed from "Token utilization" → "AI Token utilization".
- **API vs OTEL visibility** in two places:
  - New **SourceMixCard** on Overview (below Model Mix) — pill bar + counts/percents per window.
  - Drill-down table got an **API / OTEL split column** with a mini stacked bar per row (`api_tokens` / `otel_tokens` now returned by `/api/dashboard/breakdown`).
- **Grip Security integration** (push + pull) — `POST/GET/DELETE /api/integrations/grip/config`, `POST /test`, `POST /sync-users` (cursor-paged pull), `POST /push-usage` (daily aggregate POST). Validates against `https://<prefix>.dep.grip.security/public/saa-s`.
- **Rippling HRIS integration** (pull) — `POST/GET/DELETE /api/integrations/rippling/config`, `POST /test`, `POST /sync-workers` (cursor-paged `/platform/api/employees`).
- **Rippling-style CSV import** — `POST /api/integrations/rippling/csv-import` accepts multipart upload. Auto-detects columns: `email`, `name`, `department`, `team`/`group`, `manager email`, `title`. Idempotent upserts on email. Verified: 3 imported, 1 skipped (no email), columns echoed back.
- **/integrations page** in the sidebar (`nav-integrations`): two connection cards (Grip / Rippling) with key form, test/sync/disconnect actions, plus a Census CSV import card with file picker + result stats.

## Implemented (2026-02 v4 — re-skin to Sequoia palette)
- Swapped the design system from Klein-blue + IBM Plex / Chivo to **Sequoia-style forest green + DM Sans**:
  - `--brand: #0D3D2E` (deep forest, primary buttons / chart strokes)
  - `--brand-hover: #0A2E22`
  - `--brand-accent: #16A34A` (bright green, healthy status & success)
  - `--brand-tint: #DCFAE6` (mint, active nav pill / healthy status pill background)
  - `--text-primary: #0F1F1A` (dark forest near-black; replaces #05050A)
  - Font: **DM Sans** (400/500/600/700/800/900) for body + headings (`.font-heading` keeps tighter tracking), **JetBrains Mono** retained for numbers/code.
- Single-sweep replaced all `#002FA7` / `#002277` / `#05050A` hex usages across 14 components & pages. Tailwind HSL tokens (`--primary`, `--accent`, `--ring`, etc.) rebased to green hue 153/144.
- Nav active state, focus ring, input focus shadow, and CSS-only states all key off the new variables — no hardcoded blue remains.

## Implemented (2026-02 v3 — multi-server split)
- **Dedicated OTEL target server**: a separate FastAPI process at `/app/otel_target/server.py` runs on port `:8002` under its own supervisor program (`/etc/supervisor/conf.d/otel_target.conf`).
- Main API server (port `:8001`) no longer owns the OTEL receive logic; it exposes the dedicated target externally via a transparent proxy at **`POST /api/otel-receiver/v1/ingest`** (and a backwards-compatible alias at `POST /api/ingest/otel`). The proxy forwards method, body, headers, and query params.
- New OTEL target health endpoint: `GET /api/otel-receiver/healthz`. Responses include `"receiver": "otel-target:8002"` so it's obvious where the metric landed.
- OTEL Setup page now leads with a 3-node architecture diagram (Frontend :3000 → API :8001 → OTEL target :8002) and the live config defaults to the proxy URL.
- Ingestion page snippet updated to point at `/api/otel-receiver/v1/ingest`.

## Implemented (2026-02 v2 + iteration 3)
- **Real-time OTEL strip on Dashboard**: live tokens / cost / active users / OTEL events / top spender, polled every 5s. Animated scrolling event ticker. Pulsing green dot + Pause/Resume control for the demo OTEL simulator.
- **OTEL live simulator**: backend async task writing 1-3 synthetic OTEL events every 5-9 s; toggleable via `/api/realtime/simulator?enabled=true|false`. Auto-starts unless `DISABLE_SIM` env is set.
- **Budget engine**: per-group monthly USD limits seeded for all 9 groups. `GET /api/budgets` returns spent_usd, remaining_usd, pct_used, status (healthy / warning / over). `PATCH /api/budgets/{id}` updates a limit.
- **Budget increase request workflow**: managers submit a request via the Budgets page (`POST /api/budget-requests`); admins approve or reject inline. Approval automatically raises the underlying group budget; rejection leaves it untouched.
- **Budgets page** (`/budgets`): 4 top metrics, department filter, 9 BudgetCards with progress bars, increase modal (Shadcn Dialog), requests table with three status tabs.
- **Dashboard "Monthly budget pulse" widget**: top-6 budget cards inline, each linking to /budgets.
- **Sidebar Budgets nav item**.
- **Bug fix**: `.surface` moved into `@layer components` so Tailwind background utilities (e.g. dark accent cards) reliably override it.
- **Quality fix**: clipboard `navigator.clipboard.writeText` calls are now `try/catch`-wrapped on the Ingestion and OTEL Setup pages.

## Prioritised backlog (updated)
- **P1** — Per-user budget tier with auto-throttle (block requests once user exceeds personal share).
- **P1** — Email/Slack notification when a budget hits 80% / 100% and when a budget request is submitted or decided.
- **P1** — Real OTLP/HTTP-protobuf receiver compatible with the OpenTelemetry SDK directly (current OTEL receiver accepts a simplified JSON envelope).
- **P2** — Cost forecasting based on current trajectory; flag groups that will exceed their budget by month-end.
- **P2** — CSV export of any drill-down or recent events table.
- **P2** — Auth (JWT or Emergent Google) so cost data isn't world-readable on a public URL; gate Approve/Reject behind an admin role.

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
