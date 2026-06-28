"""AI Token Monitoring API.

Tracks Claude / Anthropic token usage across organisational hierarchy
(department -> group -> manager -> user) with both a direct REST ingestion
endpoint and an OTEL-style ingestion endpoint that understands Claude Code's
`claude_code.token.usage` / `claude_code.cost.usage` metrics.
"""

from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import APIRouter, FastAPI, HTTPException, Query
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import BaseModel, Field
from starlette.middleware.cors import CORSMiddleware

from pricing import PRICING, compute_cost, model_family
from seed_data import ensure_seed

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / ".env")

mongo_url = os.environ["MONGO_URL"]
client = AsyncIOMotorClient(mongo_url)
db = client[os.environ["DB_NAME"]]

app = FastAPI(title="AI Token Monitor")
api = APIRouter(prefix="/api")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s :: %(message)s")
logger = logging.getLogger("token-monitor")


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------
class UsageIngest(BaseModel):
    user_email: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    session_id: str | None = None
    timestamp: str | None = None  # ISO 8601


class OtelMetric(BaseModel):
    """Simplified OTLP-style metric payload Claude Code can emit via collector."""

    metric_name: str  # claude_code.token.usage | claude_code.cost.usage
    value: float
    attributes: dict[str, Any] = Field(default_factory=dict)
    timestamp: str | None = None


class OtelBatch(BaseModel):
    resource_attributes: dict[str, Any] = Field(default_factory=dict)
    metrics: list[OtelMetric]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _strip_id(d: dict) -> dict:
    d.pop("_id", None)
    return d


async def _resolve_user(email: str) -> dict | None:
    return await db.users.find_one({"email": email})


async def _record_event(event: dict) -> None:
    await db.usage_events.insert_one(event)


# ---------------------------------------------------------------------------
# Health / meta
# ---------------------------------------------------------------------------
@api.get("/")
async def root():
    return {"service": "ai-token-monitor", "status": "ok"}


@api.get("/pricing")
async def get_pricing():
    return PRICING


# ---------------------------------------------------------------------------
# Org hierarchy
# ---------------------------------------------------------------------------
@api.get("/org/departments")
async def list_departments():
    docs = await db.departments.find({}, {"_id": 0}).to_list(500)
    return docs


@api.get("/org/groups")
async def list_groups(department_id: str | None = None):
    q = {"department_id": department_id} if department_id else {}
    return await db.groups.find(q, {"_id": 0}).to_list(500)


@api.get("/org/managers")
async def list_managers():
    return await db.managers.find({}, {"_id": 0}).to_list(500)


@api.get("/org/users")
async def list_users():
    return await db.users.find({}, {"_id": 0}).to_list(2000)


# ---------------------------------------------------------------------------
# Ingestion: direct API
# ---------------------------------------------------------------------------
@api.post("/ingest/usage")
async def ingest_usage(payload: UsageIngest):
    user = await _resolve_user(payload.user_email)
    if not user:
        raise HTTPException(status_code=404, detail=f"Unknown user: {payload.user_email}")

    cost = compute_cost(
        payload.model,
        payload.input_tokens,
        payload.output_tokens,
        payload.cache_read_tokens,
        payload.cache_creation_tokens,
    )
    ts = payload.timestamp or now_iso()
    event = {
        "id": str(uuid.uuid4()),
        "user_id": user["id"],
        "manager_id": user["manager_id"],
        "group_id": user["group_id"],
        "department_id": user["department_id"],
        "model": payload.model,
        "input_tokens": payload.input_tokens,
        "output_tokens": payload.output_tokens,
        "cache_read_tokens": payload.cache_read_tokens,
        "cache_creation_tokens": payload.cache_creation_tokens,
        "total_tokens": (
            payload.input_tokens
            + payload.output_tokens
            + payload.cache_read_tokens
            + payload.cache_creation_tokens
        ),
        "cost_usd": cost,
        "source": "API",
        "session_id": payload.session_id or str(uuid.uuid4()),
        "timestamp": ts,
    }
    await _record_event(event)
    return {"accepted": 1, "cost_usd": cost, "event_id": event["id"]}


# ---------------------------------------------------------------------------
# Ingestion: OTEL receiver
# ---------------------------------------------------------------------------
@api.post("/ingest/otel")
async def ingest_otel(batch: OtelBatch):
    """Accept a batch of OTLP-style Claude Code metrics.

    Claude Code exports `claude_code.token.usage` with `type` in
    {input, output, cacheRead, cacheCreation} and `model` attribute.
    We group by (session_id + timestamp bucket + model) into a single event row.
    """
    grouped: dict[tuple, dict] = {}
    accepted = 0
    skipped = 0

    res = batch.resource_attributes or {}
    res_email = res.get("user.email") or res.get("enduser.id")
    res_dept = res.get("department")

    for m in batch.metrics:
        attrs = {**res, **(m.attributes or {})}
        email = attrs.get("user.email") or attrs.get("enduser.id") or res_email
        if not email:
            skipped += 1
            continue
        user = await _resolve_user(email)
        if not user:
            skipped += 1
            continue

        model = attrs.get("model") or "claude-sonnet-4-5"
        session_id = attrs.get("session.id") or str(uuid.uuid4())
        ts = m.timestamp or now_iso()
        bucket_key = (user["id"], session_id, model, ts[:13])  # hour bucket

        evt = grouped.setdefault(
            bucket_key,
            {
                "id": str(uuid.uuid4()),
                "user_id": user["id"],
                "manager_id": user["manager_id"],
                "group_id": user["group_id"],
                "department_id": user["department_id"],
                "model": model,
                "input_tokens": 0,
                "output_tokens": 0,
                "cache_read_tokens": 0,
                "cache_creation_tokens": 0,
                "total_tokens": 0,
                "cost_usd": 0.0,
                "source": "OTEL",
                "session_id": session_id,
                "timestamp": ts,
                "otel_department": res_dept,
            },
        )

        if m.metric_name == "claude_code.token.usage":
            tok_type = (attrs.get("type") or "").lower()
            v = int(m.value)
            if tok_type == "input":
                evt["input_tokens"] += v
            elif tok_type == "output":
                evt["output_tokens"] += v
            elif tok_type in ("cacheread", "cache_read"):
                evt["cache_read_tokens"] += v
            elif tok_type in ("cachecreation", "cache_creation"):
                evt["cache_creation_tokens"] += v
            else:
                evt["input_tokens"] += v
        elif m.metric_name == "claude_code.cost.usage":
            evt["cost_usd"] += float(m.value)
        accepted += 1

    # Finalise: compute cost where not provided & total
    docs = []
    for evt in grouped.values():
        evt["total_tokens"] = (
            evt["input_tokens"]
            + evt["output_tokens"]
            + evt["cache_read_tokens"]
            + evt["cache_creation_tokens"]
        )
        if evt["cost_usd"] <= 0 and evt["total_tokens"] > 0:
            evt["cost_usd"] = compute_cost(
                evt["model"],
                evt["input_tokens"],
                evt["output_tokens"],
                evt["cache_read_tokens"],
                evt["cache_creation_tokens"],
            )
        docs.append(evt)

    if docs:
        await db.usage_events.insert_many(docs)

    return {"accepted_metrics": accepted, "skipped": skipped, "events_written": len(docs)}


# ---------------------------------------------------------------------------
# Recent ingestion events
# ---------------------------------------------------------------------------
@api.get("/events/recent")
async def recent_events(limit: int = 50, source: str | None = None):
    q: dict[str, Any] = {}
    if source in ("API", "OTEL"):
        q["source"] = source
    docs = (
        await db.usage_events.find(q, {"_id": 0})
        .sort("timestamp", -1)
        .to_list(min(max(1, limit), 200))
    )
    # enrich with user / department / group names
    user_ids = list({d["user_id"] for d in docs})
    dept_ids = list({d["department_id"] for d in docs})
    grp_ids = list({d["group_id"] for d in docs})
    users = {
        u["id"]: u
        for u in await db.users.find({"id": {"$in": user_ids}}, {"_id": 0}).to_list(2000)
    }
    depts = {
        d["id"]: d["name"]
        for d in await db.departments.find({"id": {"$in": dept_ids}}, {"_id": 0}).to_list(500)
    }
    grps = {
        g["id"]: g["name"]
        for g in await db.groups.find({"id": {"$in": grp_ids}}, {"_id": 0}).to_list(500)
    }
    for d in docs:
        u = users.get(d["user_id"], {})
        d["user_name"] = u.get("name")
        d["user_email"] = u.get("email")
        d["department_name"] = depts.get(d["department_id"])
        d["group_name"] = grps.get(d["group_id"])
    return docs


# ---------------------------------------------------------------------------
# Dashboard aggregations
# ---------------------------------------------------------------------------
def _date_range(days: int) -> tuple[str, str]:
    end = datetime.now(timezone.utc)
    start = (end - timedelta(days=days)).replace(hour=0, minute=0, second=0, microsecond=0)
    return start.isoformat(), end.isoformat()


@api.get("/dashboard/summary")
async def dashboard_summary(days: int = 1):
    """KPIs for the given lookback window (default today)."""
    start_iso, end_iso = _date_range(days)
    pipeline = [
        {"$match": {"timestamp": {"$gte": start_iso, "$lte": end_iso}}},
        {
            "$group": {
                "_id": None,
                "total_tokens": {"$sum": "$total_tokens"},
                "input_tokens": {"$sum": "$input_tokens"},
                "output_tokens": {"$sum": "$output_tokens"},
                "cost_usd": {"$sum": "$cost_usd"},
                "users": {"$addToSet": "$user_id"},
                "events": {"$sum": 1},
            }
        },
    ]
    res = await db.usage_events.aggregate(pipeline).to_list(1)
    base = res[0] if res else {
        "total_tokens": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "cost_usd": 0,
        "users": [],
        "events": 0,
    }

    # Top model (by tokens)
    top_model_doc = await db.usage_events.aggregate(
        [
            {"$match": {"timestamp": {"$gte": start_iso, "$lte": end_iso}}},
            {"$group": {"_id": "$model", "tokens": {"$sum": "$total_tokens"}}},
            {"$sort": {"tokens": -1}},
            {"$limit": 1},
        ]
    ).to_list(1)
    top_model = top_model_doc[0]["_id"] if top_model_doc else None

    return {
        "window_days": days,
        "total_tokens": int(base.get("total_tokens", 0) or 0),
        "input_tokens": int(base.get("input_tokens", 0) or 0),
        "output_tokens": int(base.get("output_tokens", 0) or 0),
        "cost_usd": round(float(base.get("cost_usd", 0) or 0), 2),
        "active_users": len(base.get("users", []) or []),
        "events": int(base.get("events", 0) or 0),
        "top_model": top_model,
        "top_model_family": model_family(top_model) if top_model else None,
    }


@api.get("/dashboard/timeseries")
async def dashboard_timeseries(days: int = 14):
    start_iso, end_iso = _date_range(days)
    pipeline = [
        {"$match": {"timestamp": {"$gte": start_iso, "$lte": end_iso}}},
        {
            "$group": {
                "_id": {"day": {"$substr": ["$timestamp", 0, 10]}, "model": "$model"},
                "tokens": {"$sum": "$total_tokens"},
                "cost": {"$sum": "$cost_usd"},
            }
        },
        {"$sort": {"_id.day": 1}},
    ]
    rows = await db.usage_events.aggregate(pipeline).to_list(2000)

    by_day: dict[str, dict] = {}
    for r in rows:
        day = r["_id"]["day"]
        model = r["_id"]["model"]
        fam = model_family(model)
        bucket = by_day.setdefault(
            day,
            {"day": day, "tokens": 0, "cost": 0.0, "Sonnet": 0, "Opus": 0, "Haiku": 0},
        )
        bucket["tokens"] += int(r["tokens"])
        bucket["cost"] += float(r["cost"])
        bucket[fam] += int(r["tokens"])

    # Fill missing days with zeros
    series = []
    today = datetime.now(timezone.utc).date()
    for i in range(days, -1, -1):
        d = (today - timedelta(days=i)).isoformat()
        if d in by_day:
            entry = by_day[d]
            entry["cost"] = round(entry["cost"], 2)
            series.append(entry)
        else:
            series.append(
                {"day": d, "tokens": 0, "cost": 0.0, "Sonnet": 0, "Opus": 0, "Haiku": 0}
            )
    return series


@api.get("/dashboard/breakdown")
async def dashboard_breakdown(
    dimension: str = Query("department", pattern="^(department|group|manager|user)$"),
    days: int = 7,
):
    start_iso, end_iso = _date_range(days)
    field_map = {
        "department": "department_id",
        "group": "group_id",
        "manager": "manager_id",
        "user": "user_id",
    }
    group_field = field_map[dimension]

    pipeline = [
        {"$match": {"timestamp": {"$gte": start_iso, "$lte": end_iso}}},
        {
            "$group": {
                "_id": f"${group_field}",
                "tokens": {"$sum": "$total_tokens"},
                "input_tokens": {"$sum": "$input_tokens"},
                "output_tokens": {"$sum": "$output_tokens"},
                "cost": {"$sum": "$cost_usd"},
                "events": {"$sum": 1},
                "users": {"$addToSet": "$user_id"},
            }
        },
        {"$sort": {"tokens": -1}},
    ]
    rows = await db.usage_events.aggregate(pipeline).to_list(2000)

    # name lookup
    coll_map = {
        "department": db.departments,
        "group": db.groups,
        "manager": db.managers,
        "user": db.users,
    }
    ids = [r["_id"] for r in rows if r["_id"]]
    names = {
        d["id"]: d
        for d in await coll_map[dimension].find({"id": {"$in": ids}}, {"_id": 0}).to_list(5000)
    }

    out = []
    for r in rows:
        meta = names.get(r["_id"], {})
        out.append(
            {
                "id": r["_id"],
                "name": meta.get("name", "Unassigned"),
                "email": meta.get("email"),
                "tokens": int(r["tokens"]),
                "input_tokens": int(r["input_tokens"]),
                "output_tokens": int(r["output_tokens"]),
                "cost_usd": round(float(r["cost"]), 2),
                "events": int(r["events"]),
                "user_count": len(r.get("users", [])),
            }
        )
    return out


@api.get("/dashboard/model-mix")
async def dashboard_model_mix(days: int = 7):
    start_iso, end_iso = _date_range(days)
    rows = await db.usage_events.aggregate(
        [
            {"$match": {"timestamp": {"$gte": start_iso, "$lte": end_iso}}},
            {
                "$group": {
                    "_id": "$model",
                    "tokens": {"$sum": "$total_tokens"},
                    "cost": {"$sum": "$cost_usd"},
                }
            },
            {"$sort": {"tokens": -1}},
        ]
    ).to_list(20)
    return [
        {
            "model": r["_id"],
            "family": model_family(r["_id"]),
            "tokens": int(r["tokens"]),
            "cost_usd": round(float(r["cost"]), 2),
        }
        for r in rows
    ]


@api.get("/dashboard/source-mix")
async def dashboard_source_mix(days: int = 7):
    start_iso, end_iso = _date_range(days)
    rows = await db.usage_events.aggregate(
        [
            {"$match": {"timestamp": {"$gte": start_iso, "$lte": end_iso}}},
            {"$group": {"_id": "$source", "events": {"$sum": 1}, "tokens": {"$sum": "$total_tokens"}}},
        ]
    ).to_list(10)
    return [
        {"source": r["_id"], "events": int(r["events"]), "tokens": int(r["tokens"])} for r in rows
    ]


# ---------------------------------------------------------------------------
# Reseed (dev convenience)
# ---------------------------------------------------------------------------
@api.post("/admin/reseed")
async def reseed():
    await db.usage_events.delete_many({})
    await db.users.delete_many({})
    await db.managers.delete_many({})
    await db.groups.delete_many({})
    await db.departments.delete_many({})
    seeded = await ensure_seed(db)
    return {"seeded": seeded}


# ---------------------------------------------------------------------------
# Startup
# ---------------------------------------------------------------------------
@app.on_event("startup")
async def on_startup():
    try:
        seeded = await ensure_seed(db)
        if seeded:
            logger.info("Demo organisation + usage seeded.")
        else:
            logger.info("Existing data found; skipping seed.")
    except Exception as e:
        logger.exception("Seed failed: %s", e)


@app.on_event("shutdown")
async def on_shutdown():
    client.close()


app.include_router(api)

app.add_middleware(
    CORSMiddleware,
    allow_credentials=True,
    allow_origins=os.environ.get("CORS_ORIGINS", "*").split(","),
    allow_methods=["*"],
    allow_headers=["*"],
)
