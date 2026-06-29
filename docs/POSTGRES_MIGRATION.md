# PostgreSQL Migration — Preparation Pack

**Status:** Code stays on **MongoDB** for now. This document is the blueprint
for moving the AI Token Monitor backend (`/app/backend/server.py` +
`/app/otel_target/server.py`) from MongoDB → PostgreSQL when you're ready.

Two processes touch the DB:

| Process | File | Connection |
|---|---|---|
| Core API | `backend/server.py` | `motor.motor_asyncio.AsyncIOMotorClient(MONGO_URL)[DB_NAME]` |
| OTEL target | `otel_target/server.py` | same |

Both must be cut over together (they share collections like `usage_events` and `otel_raw`).

---

## 1. Recommended target stack

| Concern | Recommendation | Why |
|---|---|---|
| Driver | **asyncpg** | Fastest async Postgres driver. |
| ORM | **SQLAlchemy 2.0 async** | Typed, integrates with FastAPI, supports `JSONB`. |
| Migrations | **Alembic** | Standard for SQLAlchemy. |
| Pool | `create_async_engine(..., pool_size=10, max_overflow=20)` | Two processes × ~10 conns. |
| JSON columns | `JSONB` | For `otel_raw.payload`, integration configs, notification configs. |
| Time-series | Keep `usage_events` as a normal table first. Add **TimescaleDB** hypertable later if events scale beyond ~50M rows. |
| IDs | Keep current `id` string (UUID4) as **PK** to avoid touching every join. Use `TEXT PRIMARY KEY`. |
| Timestamps | `TIMESTAMPTZ` everywhere; store ISO already produced by code as-is, but cast at insert. |

---

## 2. Collection → Table mapping

15 collections are in use. All come from grep across `server.py`, `otel_target/server.py`,
`seed_data.py`, `anthropic_admin.py`, `integrations.py`:

```
admin_keys           anthropic_buckets    anthropic_costs      anthropic_syncs
budget_requests      budgets              departments          groups
integrations         managers             notifications        otel_raw
usage_events         users
```

(`db.command` is the Mongo admin ping — replace with `SELECT 1;`.)

### 2.1 Org hierarchy

```sql
CREATE TABLE departments (
  id           TEXT PRIMARY KEY,
  name         TEXT NOT NULL UNIQUE,
  created_at   TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE groups (
  id            TEXT PRIMARY KEY,
  name          TEXT NOT NULL,
  department_id TEXT NOT NULL REFERENCES departments(id) ON DELETE CASCADE,
  manager_id    TEXT REFERENCES managers(id) ON DELETE SET NULL,
  created_at    TIMESTAMPTZ DEFAULT now()
);
CREATE INDEX idx_groups_dept ON groups(department_id);
CREATE INDEX idx_groups_mgr  ON groups(manager_id);

CREATE TABLE managers (
  id            TEXT PRIMARY KEY,
  name          TEXT NOT NULL,
  email         TEXT UNIQUE,
  department_id TEXT REFERENCES departments(id) ON DELETE SET NULL,
  created_at    TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE users (
  id            TEXT PRIMARY KEY,
  name          TEXT NOT NULL,
  email         TEXT UNIQUE,
  title         TEXT,
  department_id TEXT REFERENCES departments(id) ON DELETE SET NULL,
  group_id      TEXT REFERENCES groups(id)       ON DELETE SET NULL,
  manager_id    TEXT REFERENCES managers(id)     ON DELETE SET NULL,
  source        TEXT,        -- 'seed' | 'rippling' | 'csv' | 'grip'
  active        BOOLEAN DEFAULT TRUE,
  created_at    TIMESTAMPTZ DEFAULT now(),
  updated_at    TIMESTAMPTZ DEFAULT now()
);
CREATE INDEX idx_users_email ON users(email);
CREATE INDEX idx_users_group ON users(group_id);
```

> Note: `groups.manager_id` and `managers.department_id` create a soft cycle.
> Use `DEFERRABLE INITIALLY DEFERRED` FKs or create the tables, then add the FK.

### 2.2 Usage events (hot path)

```sql
CREATE TABLE usage_events (
  id              TEXT PRIMARY KEY,
  user_id         TEXT REFERENCES users(id) ON DELETE SET NULL,
  session_id      TEXT,
  model           TEXT NOT NULL,
  source          TEXT NOT NULL,        -- 'API' | 'OTEL'
  received_by     TEXT,                 -- 'otel-target:8002/protobuf' etc.
  input_tokens    INTEGER DEFAULT 0,
  output_tokens  INTEGER DEFAULT 0,
  cache_read_tokens     INTEGER DEFAULT 0,
  cache_creation_tokens INTEGER DEFAULT 0,
  total_tokens    INTEGER GENERATED ALWAYS AS
    (input_tokens + output_tokens + cache_read_tokens + cache_creation_tokens) STORED,
  cost_usd        NUMERIC(12,6) NOT NULL DEFAULT 0,
  ts              TIMESTAMPTZ NOT NULL,
  raw_audit_id    TEXT,                 -- FK to otel_raw.id (nullable)
  meta            JSONB
);
CREATE INDEX idx_ue_ts        ON usage_events(ts DESC);
CREATE INDEX idx_ue_user_ts   ON usage_events(user_id, ts DESC);
CREATE INDEX idx_ue_model_ts  ON usage_events(model, ts DESC);
CREATE INDEX idx_ue_source_ts ON usage_events(source, ts DESC);
```

**Optional TimescaleDB upgrade** (when row count > ~50M):
```sql
SELECT create_hypertable('usage_events', 'ts', chunk_time_interval => INTERVAL '7 days');
```

### 2.3 Budgets

```sql
CREATE TABLE budgets (
  id           TEXT PRIMARY KEY,
  scope_type   TEXT NOT NULL,   -- 'org' | 'department' | 'group' | 'manager' | 'user'
  scope_id     TEXT NOT NULL,   -- '' for org, else FK-shaped string
  limit_usd    NUMERIC(12,2) NOT NULL,
  source       TEXT,            -- 'manual' | 'auto_history' | 'rolled_up' | 'cascaded' | 'anthropic_workspace'
  period       TEXT DEFAULT 'monthly',
  created_at   TIMESTAMPTZ DEFAULT now(),
  updated_at   TIMESTAMPTZ DEFAULT now(),
  UNIQUE (scope_type, scope_id)
);
CREATE INDEX idx_budgets_scope ON budgets(scope_type);

CREATE TABLE budget_requests (
  id              TEXT PRIMARY KEY,
  group_id        TEXT NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
  manager_id      TEXT REFERENCES managers(id) ON DELETE SET NULL,
  current_limit   NUMERIC(12,2),
  requested_limit NUMERIC(12,2) NOT NULL,
  reason          TEXT,
  status          TEXT NOT NULL DEFAULT 'pending', -- 'pending' | 'approved' | 'rejected'
  decided_by      TEXT,
  decided_at      TIMESTAMPTZ,
  created_at      TIMESTAMPTZ DEFAULT now()
);
CREATE INDEX idx_br_status ON budget_requests(status, created_at DESC);
```

### 2.4 OTEL raw audit

```sql
CREATE TABLE otel_raw (
  id                TEXT PRIMARY KEY,
  protocol          TEXT NOT NULL,        -- 'json' | 'protobuf'
  byte_count        INTEGER,
  received_at       TIMESTAMPTZ DEFAULT now(),
  payload           BYTEA,                -- raw bytes (protobuf) or json text bytes
  headers           JSONB,
  parsed_event_ids  TEXT[],
  parsed_count      INTEGER DEFAULT 0,
  parse_error       TEXT
);
CREATE INDEX idx_otel_raw_recv ON otel_raw(received_at DESC);
```

### 2.5 Anthropic Admin pulls

```sql
CREATE TABLE admin_keys (
  id          TEXT PRIMARY KEY,     -- 'anthropic'
  api_key     TEXT NOT NULL,
  updated_at  TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE anthropic_syncs (
  id            TEXT PRIMARY KEY,
  started_at    TIMESTAMPTZ NOT NULL,
  finished_at   TIMESTAMPTZ,
  status        TEXT NOT NULL,        -- 'running' | 'ok' | 'error'
  from_date     DATE,
  to_date       DATE,
  buckets_seen  INTEGER DEFAULT 0,
  error         TEXT
);

CREATE TABLE anthropic_buckets (
  id              TEXT PRIMARY KEY,
  sync_id         TEXT REFERENCES anthropic_syncs(id) ON DELETE CASCADE,
  workspace_id    TEXT,
  workspace_name  TEXT,
  model           TEXT,
  day             DATE NOT NULL,
  input_tokens    BIGINT DEFAULT 0,
  output_tokens   BIGINT DEFAULT 0,
  cache_read_tokens     BIGINT DEFAULT 0,
  cache_creation_tokens BIGINT DEFAULT 0,
  meta            JSONB,
  UNIQUE (workspace_id, model, day)
);
CREATE INDEX idx_anth_buckets_day ON anthropic_buckets(day DESC);

CREATE TABLE anthropic_costs (
  id            TEXT PRIMARY KEY,
  sync_id       TEXT REFERENCES anthropic_syncs(id) ON DELETE CASCADE,
  workspace_id  TEXT,
  day           DATE NOT NULL,
  cost_usd      NUMERIC(12,4),
  meta          JSONB,
  UNIQUE (workspace_id, day)
);
```

### 2.6 Integrations + Notifications (config blobs)

```sql
CREATE TABLE integrations (
  id          TEXT PRIMARY KEY,         -- 'grip' | 'rippling'
  config      JSONB NOT NULL,           -- {api_key, prefix, base_url, ...}
  updated_at  TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE notifications (
  id          TEXT PRIMARY KEY,         -- 'email' | 'teams'
  config      JSONB NOT NULL,           -- {api_key, from, to[], webhook_url, digest_mode}
  updated_at  TIMESTAMPTZ DEFAULT now()
);
```

---

## 3. Mongo operator → SQL translation cheat sheet

The 80% that appears in `server.py`:

| Mongo | Postgres |
|---|---|
| `db.users.find_one({"email": e})` | `SELECT * FROM users WHERE email=$1 LIMIT 1` |
| `db.users.find({"id": {"$in": ids}})` | `SELECT * FROM users WHERE id = ANY($1::text[])` |
| `db.usage_events.insert_one(ev)` | `INSERT INTO usage_events (...) VALUES (...)` |
| `db.usage_events.aggregate([...])` | Pipeline → SQL (see § 4) |
| `db.budgets.update_one({k:v}, {"$set": {...}}, upsert=True)` | `INSERT ... ON CONFLICT (scope_type, scope_id) DO UPDATE SET ...` |
| `db.x.count_documents(q)` | `SELECT count(*) FROM x WHERE ...` |
| `db.command("ping")` | `SELECT 1` |

### 3.1 Common aggregation pipelines used

The codebase does five hot aggregations on `usage_events`:

1. **KPIs (summary)** — sum tokens, sum cost, distinct users in window.
2. **Time-series** — group by day(ts), model.
3. **Breakdown** — group by user/group/dept/manager, split by source (API vs OTEL).
4. **Model mix** — group by model.
5. **Source mix** — group by source.

#### Example: KPI summary

Mongo (current):
```python
db.usage_events.aggregate([
    {"$match": {"ts": {"$gte": since}}},
    {"$group": {"_id": None,
                "tokens": {"$sum": "$total_tokens"},
                "cost":   {"$sum": "$cost_usd"},
                "users":  {"$addToSet": "$user_id"}}},
    {"$project": {"tokens": 1, "cost": 1,
                  "active_users": {"$size": "$users"}}}
])
```

Postgres:
```sql
SELECT
  COALESCE(SUM(total_tokens), 0)             AS tokens,
  COALESCE(SUM(cost_usd),     0)             AS cost,
  COUNT(DISTINCT user_id)                    AS active_users
FROM usage_events
WHERE ts >= $1;
```

#### Example: Breakdown with API/OTEL split

```sql
SELECT
  u.group_id                                                              AS dim_id,
  g.name                                                                  AS dim_name,
  SUM(CASE WHEN ue.source='API'  THEN ue.total_tokens ELSE 0 END)         AS api_tokens,
  SUM(CASE WHEN ue.source='OTEL' THEN ue.total_tokens ELSE 0 END)         AS otel_tokens,
  SUM(ue.cost_usd)                                                        AS cost_usd
FROM usage_events ue
JOIN users  u ON u.id = ue.user_id
JOIN groups g ON g.id = u.group_id
WHERE ue.ts >= $1
GROUP BY u.group_id, g.name
ORDER BY cost_usd DESC
LIMIT 2000;
```

#### Example: Daily time-series stacked by model

```sql
SELECT
  date_trunc('day', ts)::date AS day,
  model,
  SUM(total_tokens)           AS tokens,
  SUM(cost_usd)               AS cost
FROM usage_events
WHERE ts >= $1
GROUP BY 1, 2
ORDER BY 1;
```

---

## 4. Bootstrap files to add at migration time

> Don't add these now — they're listed so future-you knows exactly what to create.

```
/app/backend/
├── db.py                # async engine + SessionLocal
├── models.py            # SQLAlchemy 2.0 declarative models
├── migrations/          # Alembic
│   ├── env.py
│   └── versions/
└── repositories/        # one file per aggregate (usage, budgets, otel_raw, ...)
```

**`db.py` skeleton**

```python
import os
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

DATABASE_URL = os.environ["DATABASE_URL"]  # postgresql+asyncpg://...

engine = create_async_engine(DATABASE_URL, pool_size=10, max_overflow=20, future=True)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)
```

**FastAPI dep**

```python
from fastapi import Depends
async def get_session():
    async with SessionLocal() as s:
        yield s
```

---

## 5. Data export from MongoDB

When you're ready, dump current Mongo data to JSONL then bulk-load with `COPY`:

```bash
# 1. Dump each collection
for c in usage_events budgets budget_requests otel_raw users departments groups \
         managers admin_keys anthropic_buckets anthropic_costs anthropic_syncs \
         integrations notifications; do
  mongoexport --uri="$MONGO_URL" --db="$DB_NAME" --collection="$c" \
              --out="/tmp/dump/${c}.json"
done

# 2. Transform JSONL → CSV per table (Python one-off using schemas above)
# 3. Load
psql "$DATABASE_URL" -c "\copy usage_events FROM '/tmp/usage_events.csv' CSV HEADER"
```

**Gotchas to handle in the transform script**

- `_id` → drop (we use string `id`).
- `ts` is already ISO string in events; cast `TIMESTAMPTZ` is fine.
- `otel_raw.payload` for protobuf rows is base64 in Mongo → decode to bytes for `BYTEA`.
- Arrays (`parsed_event_ids`) → Postgres `text[]` (`{a,b,c}` syntax in COPY).

---

## 6. Env var changes

`backend/.env` (additive — keep `MONGO_URL` during cutover):

```
DATABASE_URL=postgresql+asyncpg://USER:PASS@HOST:5432/DBNAME
```

Same line in `otel_target/.env`.

Code reads via `os.environ["DATABASE_URL"]`. **Do not** add a fallback — fail fast if missing.

---

## 7. requirements.txt deltas

Add (don't pin major versions you haven't tested):

```
sqlalchemy[asyncio]>=2.0
asyncpg>=0.29
alembic>=1.13
```

Remove (after cutover, not before):

```
motor
pymongo
```

---

## 8. Cutover order (zero data loss)

1. Provision Postgres + run DDL above.
2. Add `DATABASE_URL` to both `.env` files.
3. Land **read-side dual implementation** behind a flag (`USE_POSTGRES=false`).
4. Backfill Mongo → Postgres (§ 5). Verify row counts per table.
5. Flip `USE_POSTGRES=true` on `otel_target` first (write path is simpler).
6. Flip `USE_POSTGRES=true` on `backend`. Watch logs for 30 min.
7. Stop writing to Mongo. Run a final backfill diff.
8. Remove the dual-write code + `motor` + `MONGO_URL`.

---

## 9. What stays the same

- All API routes (`/api/...`) and request/response shapes.
- The 3-process supervisor layout (`frontend`, `backend`, `otel_target`).
- The frontend — zero changes.
- Sequoia theme, env-var protocol, `/api` prefix rule.

---

## 10. Checklist for the human running the migration

- [ ] Provision Postgres 15+ (Supabase / Neon / RDS / local).
- [ ] Apply DDL from § 2 (or convert to Alembic `0001_init.py`).
- [ ] Add `DATABASE_URL` to `backend/.env` and `otel_target/.env`.
- [ ] Pin SQLAlchemy + asyncpg in `requirements.txt` (§ 7).
- [ ] Create `backend/db.py`, `backend/models.py`, repositories.
- [ ] Rewrite the 5 hot aggregations from § 3.1 first — they cover ~60% of read traffic.
- [ ] Port `seed_data.py` to use SQLAlchemy.
- [ ] Run backfill (§ 5).
- [ ] Dual-run, verify, flip, decommission Mongo.
