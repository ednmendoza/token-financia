# AI Token Monitor

Real-time + historical utilization dashboard for **Claude / Anthropic** token spend
across an enterprise hierarchy (Org → Department → Group → Manager → User), with
**OTEL ingestion** (OTLP/HTTP JSON + Protobuf), **Anthropic Admin API** sync,
hierarchical **budgets & approval workflows**, and **Resend / Microsoft Teams**
notifications.

Built as a 3-process split: React frontend, FastAPI core API, and a dedicated
**OTEL target** server that owns OTLP/protobuf parsing.

---

## Highlights

- **Daily Claude utilization** broken down by Department / Group / Manager / Individual.
- **Two ingestion paths**:
  - **OTEL** receiver (real-time) — OTLP/HTTP JSON envelope **and** native OTLP Protobuf.
  - **Anthropic Admin Usage API** sync (historical, ~24h lag).
- **Raw audit staging**: every OTEL payload is persisted byte-for-byte before parsing.
- **Hierarchical budgets** with two strategies:
  - **Top-down cascade** — admin sets Org cap → fan out to Dept → Group → User.
  - **Bottom-up derive** — auto-derived from last-30-day Anthropic cost × 1.2.
- **Budget increase requests** with inline approve / reject and auto-email/Teams notifications.
- **Resend (email) + Microsoft Teams Incoming Webhook** notifications, with
  **daily digest** mode via scheduler.
- **OTEL setup wizard** — generates `.sh`, `settings.json`, and a full
  `otel-collector.yaml` for fleet deployment.
- **Integrations**: Grip Security (push + pull), Rippling HRIS (API + CSV import).
- **Sequoia dark theme** — deep forest green `#0D3D2E` + DM Sans typography.
- **No auth** — internal tool by design.

---

## Architecture

```mermaid
flowchart LR
    subgraph Clients["Developer Fleet"]
        CLI["Claude Code CLI<br/>OTEL exporter"]
        Collector["OTEL Collector<br/>(otel-collector.yaml)"]
    end

    subgraph Edge["Kubernetes Ingress"]
        Ingress["/api/* → :8001<br/>/*    → :3000"]
    end

    subgraph App["Application Pods"]
        FE["React 19 Frontend<br/>:3000<br/>Sequoia theme"]
        API["FastAPI Core API<br/>:8001<br/>server.py"]
        OTEL["OTEL Target<br/>:8002<br/>otel_target/server.py"]
    end

    subgraph Data["State"]
        Mongo[("MongoDB<br/>usage_events<br/>budgets<br/>otel_raw<br/>users / orgs")]
    end

    subgraph External["External Services"]
        Anthropic["Anthropic<br/>Admin Usage API"]
        Resend["Resend<br/>Email"]
        Teams["Microsoft Teams<br/>Incoming Webhook"]
        Grip["Grip Security<br/>SaaS API"]
        Rippling["Rippling HRIS<br/>/ CSV"]
    end

    CLI -- "OTLP/HTTP JSON" --> Ingress
    Collector -- "OTLP/HTTP Protobuf" --> Ingress

    Ingress --> FE
    Ingress --> API

    API -- "proxy<br/>/api/otel-receiver/*" --> OTEL
    OTEL -- "raw payload" --> Mongo
    OTEL -- "parsed usage_events" --> Mongo

    API <--> Mongo
    FE -- "REST /api/*" --> API

    API -- "GET daily usage" --> Anthropic
    API -- "send emails / digest" --> Resend
    API -- "MessageCard webhook" --> Teams
    API <-- "push usage / pull users" --> Grip
    API <-- "sync workers / CSV upload" --> Rippling
```

### Ingestion + budget evaluation sequence

```mermaid
sequenceDiagram
    autonumber
    participant Dev as Claude Code CLI
    participant API as FastAPI :8001
    participant OT as OTEL Target :8002
    participant DB as MongoDB
    participant N as Resend / Teams

    Dev->>API: POST /api/otel-receiver/v1/metrics (OTLP protobuf)
    API->>OT: proxy (method, body, headers)
    OT->>DB: insert otel_raw {payload, bytes, protocol}
    OT->>OT: parse ExportMetricsServiceRequest
    OT->>DB: insert usage_events[] (source=OTEL)
    OT->>DB: update otel_raw.parsed_event_ids
    OT-->>API: 200 {raw_audit_id, parsed_count}
    API-->>Dev: 200

    Note over API: scheduler / on-write
    API->>DB: aggregate spent vs budget (org→dept→group→user)
    alt threshold breached (80% / 100%)
        API->>N: send email (Resend) + Teams MessageCard
    end
```

### Hierarchical budget model

```mermaid
flowchart TB
    Org["Org cap (USD / month)<br/>scope=org"]
    Org -->|cascade ÷ active users| Dept["Department budget<br/>scope=department"]
    Dept --> Grp["Group budget<br/>scope=group<br/>source: anthropic_workspace<br/>or auto_history × 1.2"]
    Grp --> Mgr["Manager rollup<br/>Σ groups where manager_id matches"]
    Grp --> Usr["User budget<br/>group_budget ÷ users_in_group"]

    classDef anc fill:#0D3D2E,color:#DCFAE6,stroke:#16A34A;
    class Org anc;
```

---

## Tech stack

| Layer | Stack |
|---|---|
| Frontend | React 19, React Router 7, Recharts, Tailwind, Shadcn/UI, DM Sans + JetBrains Mono |
| Core API | FastAPI (port `8001`), Motor (async MongoDB), APScheduler |
| OTEL target | FastAPI (port `8002`), `opentelemetry-proto` |
| Database | MongoDB today (collections: `usage_events`, `budgets`, `budget_requests`, `otel_raw`, `users`, `departments`, `groups`, `managers`, `admin_keys`, `anthropic_syncs`, `anthropic_buckets`, `anthropic_costs`, `integrations`, `notifications`). **PostgreSQL migration blueprint:** [`docs/POSTGRES_MIGRATION.md`](./docs/POSTGRES_MIGRATION.md) |
| Integrations | Anthropic Admin API, Resend, MS Teams webhook, Grip Security, Rippling HRIS |
| Process mgmt | Supervisor — `frontend`, `backend`, `otel_target` |

---

## Repository layout

```
/app
├── backend/
│   ├── server.py            # Main FastAPI (port 8001) — routes, budgets, notifications, proxy
│   ├── anthropic_admin.py   # Anthropic Admin Usage API client
│   ├── integrations.py      # Grip + Rippling clients
│   ├── pricing.py           # Anthropic per-model USD pricing
│   ├── seed_data.py         # Demo org hierarchy + 30 days of events
│   └── tests/
├── otel_target/
│   └── server.py            # OTLP/protobuf + JSON receiver (port 8002)
├── frontend/
│   └── src/
│       ├── pages/           # Dashboard, Budgets, Ingestion, OtelSetup, Integrations, AnthropicSync
│       ├── components/      # Shadcn UI + KpiCard / SourceMixCard / NotificationsCard
│       └── index.css        # Sequoia theme tokens
└── memory/PRD.md            # Product requirements + changelog
```

---

## Running locally

The repo is designed to run under Supervisor inside the Emergent container.

```bash
# (re)start any of the three processes
sudo supervisorctl restart frontend
sudo supervisorctl restart backend
sudo supervisorctl restart otel_target
```

Env contracts (do **not** rewrite, only edit values):

- `backend/.env` — `MONGO_URL`, `DB_NAME`
- `frontend/.env` — `REACT_APP_BACKEND_URL`
- `otel_target/.env` — `MONGO_URL`, `DB_NAME`

Optional integration keys (set when wiring live data):

- `ANTHROPIC_ADMIN_KEY` — `sk-ant-admin-...`
- `RESEND_API_KEY` — `re_...`
- `TEAMS_WEBHOOK_URL` — Office 365 incoming webhook
- `GRIP_API_KEY` + `GRIP_PREFIX`
- `RIPPLING_API_KEY`

---

## Key API endpoints

| Verb | Path | Purpose |
|---|---|---|
| `GET` | `/api/dashboard/summary` | KPIs (tokens, cost, active users) |
| `GET` | `/api/dashboard/timeseries` | Stacked area data |
| `GET` | `/api/dashboard/breakdown` | Drill-down by dept/group/manager/user with API vs OTEL split |
| `GET` | `/api/dashboard/source-mix` | API vs OTEL share |
| `POST` | `/api/otel-receiver/v1/ingest` | OTLP JSON envelope (proxied → :8002) |
| `POST` | `/api/otel-receiver/v1/metrics` | OTLP Protobuf (proxied → :8002) |
| `GET` | `/api/otel-raw` | Raw audit list of every received payload |
| `POST` | `/api/budgets/org` | Set org-wide monthly cap |
| `POST` | `/api/budgets/cascade` | Top-down redistribute to dept/group/user |
| `POST` | `/api/budgets/derive` | Bottom-up derive from last-30-day cost × 1.2 |
| `GET` | `/api/budgets/by-scope` | Budgets filtered by scope + threshold (incl. spent_otel/spent_api split) |
| `POST` | `/api/budget-requests` | Submit increase request |
| `POST` | `/api/notifications/{email,teams}` | Configure notification channels |
| `POST` | `/api/notifications/test` | Fire test email + Teams card |
| `GET` | `/api/notifications/silent-nag` | Weekly nag-managers digest of zero-token users |
| `POST` | `/api/integrations/grip/{config,test,sync-users,push-usage}` | Grip Security |
| `POST` | `/api/integrations/rippling/{config,test,sync-workers,csv-import}` | Rippling HRIS |
| `POST` | `/api/anthropic/sync` | Pull daily usage from Anthropic Admin API |
| `GET` | `/api/adoption/summary?days=N` | OTEL-only / API-only / Both / Silent counts |

---

## Pages

| Route | What it does |
|---|---|
| `/` | **Dashboard** — real-time OTEL strip (5s poll), KPIs, time-series, model & source mix, budget pulse |
| `/budgets` | Hierarchical budgets — scope tabs, threshold slider, cascade vs re-derive, increase requests |
| `/ingestion` | API + OTEL snippets, live POST test, recent events feed with API/OTEL filter |
| `/otel-setup` | 3-node arch diagram + config generator (`.sh` / `settings.json` / `otel-collector.yaml`) |
| `/integrations` | Grip + Rippling cards, Rippling CSV import, Notifications (Resend + Teams) |
| `/anthropic-sync` | Anthropic Admin API key form + pull-by-date-range |

---

## Theme

Sequoia-style dark mode. Do not change without explicit request.

```
--brand:        #0D3D2E   /* deep forest green */
--brand-hover:  #0A2E22
--brand-accent: #16A34A   /* healthy green */
--brand-tint:   #DCFAE6   /* mint pill bg */
--text-primary: #0F1F1A
Font:           DM Sans (body + headings), JetBrains Mono (numbers)
```

---

## License

Internal tool. No license declared.
