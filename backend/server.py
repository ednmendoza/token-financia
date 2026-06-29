"""AI Token Monitoring API.

Tracks Claude / Anthropic token usage across organisational hierarchy
(department -> group -> manager -> user) with both a direct REST ingestion
endpoint and an OTEL-style ingestion endpoint that understands Claude Code's
`claude_code.token.usage` / `claude_code.cost.usage` metrics.
"""

from __future__ import annotations

import asyncio
import csv
import io
import logging
import os
import random
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import APIRouter, FastAPI, HTTPException, Query
from fastapi.responses import StreamingResponse
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import BaseModel, Field
from starlette.middleware.cors import CORSMiddleware

from anthropic_admin import (
    AnthropicAdminClient,
    AnthropicAdminError,
    collect_cost,
    collect_usage,
    mask_key,
)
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


class BudgetRequestCreate(BaseModel):
    group_id: str
    manager_id: str
    requested_limit: float
    reason: str
    justification: str | None = None


class BudgetDecision(BaseModel):
    decision: str  # "approved" | "rejected"
    note: str | None = None
    decided_by: str | None = None


class BudgetUpdate(BaseModel):
    limit_usd: float


class AdminKeyPayload(BaseModel):
    admin_key: str


class SyncRequest(BaseModel):
    start_date: str  # YYYY-MM-DD
    end_date: str    # YYYY-MM-DD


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
# Budgets
# ---------------------------------------------------------------------------
def _month_window() -> tuple[str, str]:
    now = datetime.now(timezone.utc)
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return start.isoformat(), now.isoformat()


async def _spend_by_group_this_month() -> dict[str, float]:
    start_iso, end_iso = _month_window()
    rows = await db.usage_events.aggregate(
        [
            {"$match": {"timestamp": {"$gte": start_iso, "$lte": end_iso}}},
            {"$group": {"_id": "$group_id", "spent": {"$sum": "$cost_usd"}}},
        ]
    ).to_list(500)
    return {r["_id"]: float(r["spent"]) for r in rows}


@api.get("/budgets")
async def list_budgets():
    """Return every group budget with month-to-date spend & status."""
    budgets = await db.budgets.find({}, {"_id": 0}).to_list(500)
    spend = await _spend_by_group_this_month()
    depts = {
        d["id"]: d["name"]
        for d in await db.departments.find({}, {"_id": 0}).to_list(500)
    }
    mgrs = {
        m["group_id"]: m
        for m in await db.managers.find({}, {"_id": 0}).to_list(500)
    }
    out = []
    for b in budgets:
        spent = round(spend.get(b["scope_id"], 0.0), 2)
        limit = float(b["limit_usd"])
        pct = (spent / limit * 100.0) if limit > 0 else 0.0
        if pct >= 100:
            status = "over"
        elif pct >= 80:
            status = "warning"
        else:
            status = "healthy"
        mgr = mgrs.get(b["scope_id"], {})
        out.append(
            {
                **b,
                "department_name": depts.get(b.get("department_id")),
                "manager_id": mgr.get("id"),
                "manager_name": mgr.get("name"),
                "manager_email": mgr.get("email"),
                "spent_usd": spent,
                "remaining_usd": round(max(0.0, limit - spent), 2),
                "pct_used": round(pct, 2),
                "status": status,
            }
        )
    out.sort(key=lambda r: r["pct_used"], reverse=True)
    return out


@api.patch("/budgets/{budget_id}")
async def update_budget(budget_id: str, payload: BudgetUpdate):
    res = await db.budgets.update_one(
        {"id": budget_id},
        {
            "$set": {
                "limit_usd": float(payload.limit_usd),
                "updated_at": now_iso(),
            }
        },
    )
    if res.matched_count == 0:
        raise HTTPException(status_code=404, detail="Budget not found")
    return {"updated": True}


# ---------------------------------------------------------------------------
# Budget requests
# ---------------------------------------------------------------------------
@api.post("/budget-requests")
async def create_budget_request(payload: BudgetRequestCreate):
    budget = await db.budgets.find_one({"scope_id": payload.group_id})
    if not budget:
        raise HTTPException(status_code=404, detail="Group has no budget")
    manager = await db.managers.find_one({"id": payload.manager_id})
    if not manager:
        raise HTTPException(status_code=404, detail="Unknown manager")
    if payload.requested_limit <= budget["limit_usd"]:
        raise HTTPException(
            status_code=400,
            detail=f"Requested limit must be greater than current ({budget['limit_usd']:.2f})",
        )

    group = await db.groups.find_one({"id": payload.group_id}, {"_id": 0})
    req = {
        "id": str(uuid.uuid4()),
        "group_id": payload.group_id,
        "group_name": group["name"] if group else None,
        "department_id": budget.get("department_id"),
        "manager_id": payload.manager_id,
        "manager_name": manager["name"],
        "manager_email": manager["email"],
        "current_limit": float(budget["limit_usd"]),
        "requested_limit": float(payload.requested_limit),
        "delta_usd": round(float(payload.requested_limit) - float(budget["limit_usd"]), 2),
        "reason": payload.reason,
        "justification": payload.justification,
        "status": "pending",
        "decision_note": None,
        "decided_by": None,
        "created_at": now_iso(),
        "decided_at": None,
    }
    await db.budget_requests.insert_one(req)
    req.pop("_id", None)
    return req


@api.get("/budget-requests")
async def list_budget_requests(status: str | None = None, limit: int = 100):
    q: dict = {}
    if status in ("pending", "approved", "rejected"):
        q["status"] = status
    docs = (
        await db.budget_requests.find(q, {"_id": 0})
        .sort("created_at", -1)
        .to_list(min(max(1, limit), 500))
    )
    return docs


@api.post("/budget-requests/{request_id}/decision")
async def decide_budget_request(request_id: str, payload: BudgetDecision):
    decision = payload.decision.lower()
    if decision not in ("approved", "rejected"):
        raise HTTPException(status_code=400, detail="decision must be approved|rejected")

    req = await db.budget_requests.find_one({"id": request_id})
    if not req:
        raise HTTPException(status_code=404, detail="Request not found")
    if req["status"] != "pending":
        raise HTTPException(status_code=400, detail="Request already decided")

    decided_at = now_iso()
    update = {
        "status": decision,
        "decision_note": payload.note,
        "decided_by": payload.decided_by or "admin",
        "decided_at": decided_at,
    }
    await db.budget_requests.update_one({"id": request_id}, {"$set": update})

    if decision == "approved":
        await db.budgets.update_one(
            {"scope_id": req["group_id"]},
            {
                "$set": {
                    "limit_usd": float(req["requested_limit"]),
                    "updated_at": decided_at,
                }
            },
        )
    out = {**req, **update}
    out.pop("_id", None)
    return out


# ---------------------------------------------------------------------------
# Realtime
# ---------------------------------------------------------------------------
@api.get("/realtime/live")
async def realtime_live(minutes: int = 10):
    """Snapshot of activity in the last N minutes — used by Dashboard live strip."""
    since = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
    rows = await db.usage_events.aggregate(
        [
            {"$match": {"timestamp": {"$gte": since}}},
            {
                "$group": {
                    "_id": None,
                    "tokens": {"$sum": "$total_tokens"},
                    "cost": {"$sum": "$cost_usd"},
                    "events": {"$sum": 1},
                    "users": {"$addToSet": "$user_id"},
                    "otel_events": {
                        "$sum": {"$cond": [{"$eq": ["$source", "OTEL"]}, 1, 0]}
                    },
                }
            },
        ]
    ).to_list(1)

    base = rows[0] if rows else {
        "tokens": 0, "cost": 0, "events": 0, "users": [], "otel_events": 0,
    }

    # Top spender in the window
    top_rows = await db.usage_events.aggregate(
        [
            {"$match": {"timestamp": {"$gte": since}}},
            {"$group": {"_id": "$user_id", "spent": {"$sum": "$cost_usd"}, "tokens": {"$sum": "$total_tokens"}}},
            {"$sort": {"spent": -1}},
            {"$limit": 1},
        ]
    ).to_list(1)
    top_user = None
    if top_rows:
        u = await db.users.find_one({"id": top_rows[0]["_id"]}, {"_id": 0})
        if u:
            top_user = {
                "id": u["id"],
                "name": u["name"],
                "email": u["email"],
                "spent_usd": round(float(top_rows[0]["spent"]), 2),
                "tokens": int(top_rows[0]["tokens"]),
            }

    return {
        "window_minutes": minutes,
        "tokens": int(base.get("tokens", 0) or 0),
        "cost_usd": round(float(base.get("cost", 0) or 0), 2),
        "events": int(base.get("events", 0) or 0),
        "otel_events": int(base.get("otel_events", 0) or 0),
        "active_users": len(base.get("users", []) or []),
        "top_user": top_user,
        "as_of": now_iso(),
    }


@api.get("/realtime/live-users")
async def realtime_live_users(minutes: int = 10, limit: int = 8):
    since = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
    rows = await db.usage_events.aggregate(
        [
            {"$match": {"timestamp": {"$gte": since}}},
            {
                "$group": {
                    "_id": "$user_id",
                    "tokens": {"$sum": "$total_tokens"},
                    "spent": {"$sum": "$cost_usd"},
                    "events": {"$sum": 1},
                    "last_seen": {"$max": "$timestamp"},
                    "last_model": {"$last": "$model"},
                }
            },
            {"$sort": {"spent": -1}},
            {"$limit": max(1, min(limit, 50))},
        ]
    ).to_list(50)
    ids = [r["_id"] for r in rows]
    users = {
        u["id"]: u
        for u in await db.users.find({"id": {"$in": ids}}, {"_id": 0}).to_list(500)
    }
    return [
        {
            "user_id": r["_id"],
            "name": users.get(r["_id"], {}).get("name"),
            "email": users.get(r["_id"], {}).get("email"),
            "tokens": int(r["tokens"]),
            "spent_usd": round(float(r["spent"]), 2),
            "events": int(r["events"]),
            "last_seen": r["last_seen"],
            "last_model": r.get("last_model"),
        }
        for r in rows
    ]


@api.get("/realtime/feed")
async def realtime_feed(limit: int = 12):
    docs = (
        await db.usage_events.find({}, {"_id": 0})
        .sort("timestamp", -1)
        .to_list(min(max(1, limit), 50))
    )
    ids = list({d["user_id"] for d in docs})
    grps = list({d["group_id"] for d in docs})
    users = {
        u["id"]: u
        for u in await db.users.find({"id": {"$in": ids}}, {"_id": 0}).to_list(500)
    }
    gnames = {
        g["id"]: g["name"]
        for g in await db.groups.find({"id": {"$in": grps}}, {"_id": 0}).to_list(500)
    }
    for d in docs:
        u = users.get(d["user_id"], {})
        d["user_name"] = u.get("name")
        d["user_email"] = u.get("email")
        d["group_name"] = gnames.get(d["group_id"])
    return docs


# ---------------------------------------------------------------------------
# Live OTEL simulator (demo only) — emits 1-3 events every few seconds.
# ---------------------------------------------------------------------------
_simulator_state = {"task": None, "enabled": False}


async def _simulator_loop():
    """Generate small synthetic OTEL events for the live dashboard."""
    logger.info("OTEL live simulator started")
    try:
        while _simulator_state["enabled"]:
            try:
                users = await db.users.find({}, {"_id": 0}).to_list(500)
                if not users:
                    await asyncio.sleep(5)
                    continue
                burst = random.randint(1, 3)
                docs = []
                for _ in range(burst):
                    u = random.choice(users)
                    model = random.choices(
                        ["claude-sonnet-4-5", "claude-haiku-4-5", "claude-opus-4-5"],
                        weights=[6, 3, 1],
                    )[0]
                    inp = random.randint(800, 8500)
                    out = int(inp * random.uniform(0.2, 0.5))
                    cache_r = int(inp * random.uniform(0, 0.3))
                    cost = compute_cost(model, inp, out, cache_r, 0)
                    docs.append(
                        {
                            "id": str(uuid.uuid4()),
                            "user_id": u["id"],
                            "manager_id": u["manager_id"],
                            "group_id": u["group_id"],
                            "department_id": u["department_id"],
                            "model": model,
                            "input_tokens": inp,
                            "output_tokens": out,
                            "cache_read_tokens": cache_r,
                            "cache_creation_tokens": 0,
                            "total_tokens": inp + out + cache_r,
                            "cost_usd": cost,
                            "source": "OTEL",
                            "session_id": str(uuid.uuid4()),
                            "timestamp": now_iso(),
                            "simulated": True,
                        }
                    )
                if docs:
                    await db.usage_events.insert_many(docs)
            except Exception as e:  # pragma: no cover
                logger.warning("simulator tick failed: %s", e)
            await asyncio.sleep(random.uniform(5, 9))
    finally:
        logger.info("OTEL live simulator stopped")


@api.get("/realtime/simulator")
async def simulator_status():
    return {"enabled": _simulator_state["enabled"]}


@api.post("/realtime/simulator")
async def simulator_toggle(enabled: bool = Query(...)):
    if enabled and not _simulator_state["enabled"]:
        _simulator_state["enabled"] = True
        _simulator_state["task"] = asyncio.create_task(_simulator_loop())
    elif not enabled and _simulator_state["enabled"]:
        _simulator_state["enabled"] = False
        if _simulator_state["task"]:
            _simulator_state["task"].cancel()
            _simulator_state["task"] = None
    return {"enabled": _simulator_state["enabled"]}


# ---------------------------------------------------------------------------
# Anthropic Admin API integration (enterprise pull)
# ---------------------------------------------------------------------------
def _to_iso_day(s: str, end: bool = False) -> str:
    """Accept YYYY-MM-DD or full ISO; return RFC3339 UTC midnight (or 23:59:59)."""
    if "T" in s:
        return s
    base = datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    if end:
        base = base.replace(hour=23, minute=59, second=59)
    return base.isoformat().replace("+00:00", "Z")


async def _load_admin_key() -> str | None:
    doc = await db.admin_keys.find_one({"_id": "anthropic"})
    return doc.get("key") if doc else None


@api.get("/anthropic/key/status")
async def anthropic_key_status():
    doc = await db.admin_keys.find_one({"_id": "anthropic"})
    if not doc:
        return {"configured": False}
    return {
        "configured": True,
        "masked": mask_key(doc.get("key", "")),
        "organization": doc.get("organization"),
        "saved_at": doc.get("saved_at"),
        "last_validated_at": doc.get("last_validated_at"),
    }


@api.post("/anthropic/key")
async def anthropic_save_key(payload: AdminKeyPayload):
    key = (payload.admin_key or "").strip()
    if not key.startswith("sk-ant-admin"):
        raise HTTPException(
            status_code=400,
            detail="Admin API keys must start with 'sk-ant-admin'. Use a key from Claude Console → Admin keys.",
        )
    async with AnthropicAdminClient(key) as client:
        try:
            org = await client.whoami()
        except AnthropicAdminError as e:
            raise HTTPException(status_code=e.status_code or 502, detail=f"Key validation failed: {e.detail}")
    now = now_iso()
    await db.admin_keys.update_one(
        {"_id": "anthropic"},
        {
            "$set": {
                "key": key,
                "organization": org,
                "saved_at": now,
                "last_validated_at": now,
            }
        },
        upsert=True,
    )
    return {"configured": True, "organization": org, "masked": mask_key(key)}


@api.delete("/anthropic/key")
async def anthropic_clear_key():
    await db.admin_keys.delete_one({"_id": "anthropic"})
    return {"configured": False}


@api.post("/anthropic/key/test")
async def anthropic_test_key():
    key = await _load_admin_key()
    if not key:
        raise HTTPException(status_code=400, detail="No Admin key configured")
    async with AnthropicAdminClient(key) as client:
        try:
            org = await client.whoami()
        except AnthropicAdminError as e:
            raise HTTPException(status_code=e.status_code or 502, detail=e.detail)
    await db.admin_keys.update_one(
        {"_id": "anthropic"}, {"$set": {"last_validated_at": now_iso(), "organization": org}}
    )
    return {"ok": True, "organization": org}


async def _run_sync(start: str, end: str, source: str) -> dict:
    """Perform a usage + cost pull, persist to anthropic_buckets / anthropic_costs."""
    key = await _load_admin_key()
    if not key:
        raise HTTPException(status_code=400, detail="No Admin key configured")
    s_iso = _to_iso_day(start)
    e_iso = _to_iso_day(end, end=True)

    started_at = now_iso()
    log = {
        "id": str(uuid.uuid4()),
        "started_at": started_at,
        "source": source,  # "manual" | "scheduled"
        "start_date": start,
        "end_date": end,
        "status": "running",
    }
    await db.anthropic_syncs.insert_one(log)

    try:
        async with AnthropicAdminClient(key) as client:
            usage_rows = await collect_usage(client, s_iso, e_iso)
            cost_rows = await collect_cost(client, s_iso, e_iso)
    except AnthropicAdminError as e:
        await db.anthropic_syncs.update_one(
            {"id": log["id"]},
            {"$set": {"status": "failed", "error": e.detail, "ended_at": now_iso()}},
        )
        raise HTTPException(status_code=e.status_code or 502, detail=e.detail)

    # Upsert buckets (idempotent on bucket_start + workspace + model)
    for r in usage_rows:
        await db.anthropic_buckets.update_one(
            {
                "bucket_start": r["bucket_start"],
                "workspace_id": r.get("workspace_id"),
                "model": r.get("model"),
            },
            {"$set": r},
            upsert=True,
        )
    for r in cost_rows:
        await db.anthropic_costs.update_one(
            {
                "bucket_start": r["bucket_start"],
                "workspace_id": r.get("workspace_id"),
                "description": r.get("description"),
                "model": r.get("model"),
            },
            {"$set": r},
            upsert=True,
        )

    total_cost = round(sum(float(r.get("amount_usd") or 0) for r in cost_rows), 2)
    total_tokens = sum(
        int(r.get("uncached_input_tokens") or 0)
        + int(r.get("output_tokens") or 0)
        + int(r.get("cache_read_input_tokens") or 0)
        + int(r.get("cache_creation_input_tokens") or 0)
        for r in usage_rows
    )
    summary = {
        "status": "ok",
        "ended_at": now_iso(),
        "usage_rows": len(usage_rows),
        "cost_rows": len(cost_rows),
        "total_tokens": total_tokens,
        "total_cost_usd": total_cost,
    }
    await db.anthropic_syncs.update_one({"id": log["id"]}, {"$set": summary})
    return {**summary, "id": log["id"], "start_date": start, "end_date": end}


@api.post("/anthropic/sync")
async def anthropic_sync(payload: SyncRequest):
    return await _run_sync(payload.start_date, payload.end_date, source="manual")


@api.get("/anthropic/syncs")
async def anthropic_sync_history(limit: int = 25):
    docs = (
        await db.anthropic_syncs.find({}, {"_id": 0})
        .sort("started_at", -1)
        .to_list(min(max(1, limit), 200))
    )
    return docs


@api.get("/anthropic/summary")
async def anthropic_summary(days: int = 30):
    """Aggregated stats over the pulled Anthropic Admin data."""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")

    usage_rows = await db.anthropic_buckets.aggregate(
        [
            {"$match": {"bucket_start": {"$gte": since}}},
            {
                "$group": {
                    "_id": None,
                    "tokens": {
                        "$sum": {
                            "$add": [
                                {"$ifNull": ["$uncached_input_tokens", 0]},
                                {"$ifNull": ["$output_tokens", 0]},
                                {"$ifNull": ["$cache_read_input_tokens", 0]},
                                {"$ifNull": ["$cache_creation_input_tokens", 0]},
                            ]
                        }
                    },
                    "workspaces": {"$addToSet": "$workspace_id"},
                    "models": {"$addToSet": "$model"},
                    "rows": {"$sum": 1},
                }
            },
        ]
    ).to_list(1)

    cost_rows = await db.anthropic_costs.aggregate(
        [
            {"$match": {"bucket_start": {"$gte": since}}},
            {"$group": {"_id": None, "cost": {"$sum": "$amount_usd"}, "rows": {"$sum": 1}}},
        ]
    ).to_list(1)

    by_workspace = await db.anthropic_costs.aggregate(
        [
            {"$match": {"bucket_start": {"$gte": since}}},
            {"$group": {"_id": "$workspace_id", "cost": {"$sum": "$amount_usd"}}},
            {"$sort": {"cost": -1}},
            {"$limit": 10},
        ]
    ).to_list(10)

    by_model = await db.anthropic_buckets.aggregate(
        [
            {"$match": {"bucket_start": {"$gte": since}}},
            {
                "$group": {
                    "_id": "$model",
                    "tokens": {
                        "$sum": {
                            "$add": [
                                {"$ifNull": ["$uncached_input_tokens", 0]},
                                {"$ifNull": ["$output_tokens", 0]},
                            ]
                        }
                    },
                }
            },
            {"$sort": {"tokens": -1}},
            {"$limit": 10},
        ]
    ).to_list(10)

    last = await db.anthropic_syncs.find_one({"status": "ok"}, {"_id": 0}, sort=[("started_at", -1)])

    base_u = usage_rows[0] if usage_rows else {"tokens": 0, "workspaces": [], "models": [], "rows": 0}
    base_c = cost_rows[0] if cost_rows else {"cost": 0, "rows": 0}

    return {
        "window_days": days,
        "total_tokens": int(base_u.get("tokens", 0) or 0),
        "total_cost_usd": round(float(base_c.get("cost", 0) or 0), 2),
        "workspaces": [w for w in base_u.get("workspaces", []) if w],
        "models": [m for m in base_u.get("models", []) if m],
        "usage_row_count": int(base_u.get("rows", 0) or 0),
        "cost_row_count": int(base_c.get("rows", 0) or 0),
        "by_workspace": [{"workspace_id": r["_id"], "cost_usd": round(float(r["cost"]), 2)} for r in by_workspace],
        "by_model": [{"model": r["_id"], "tokens": int(r["tokens"])} for r in by_model],
        "last_sync": last,
    }


# ---------------------------------------------------------------------------
# Daily scheduler (02:00 UTC)
# ---------------------------------------------------------------------------
_scheduler_state = {"task": None}


async def _daily_scheduler():
    while True:
        try:
            now = datetime.now(timezone.utc)
            target = now.replace(hour=2, minute=0, second=0, microsecond=0)
            if target <= now:
                target += timedelta(days=1)
            await asyncio.sleep((target - now).total_seconds())
            key = await _load_admin_key()
            if not key:
                logger.info("Daily Anthropic sync skipped: no admin key configured")
                continue
            yday = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()
            logger.info("Running scheduled Anthropic sync for %s", yday)
            try:
                await _run_sync(yday, yday, source="scheduled")
            except Exception as e:  # noqa
                logger.exception("Scheduled Anthropic sync failed: %s", e)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa
            logger.exception("Scheduler loop error: %s", e)
            await asyncio.sleep(60)


# ---------------------------------------------------------------------------
# CSV / JSON exports
# ---------------------------------------------------------------------------
def _csv_response(rows: list[dict], filename: str) -> StreamingResponse:
    buf = io.StringIO()
    if rows:
        writer = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        for r in rows:
            writer.writerow({k: ("" if v is None else v) for k, v in r.items()})
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@api.get("/export/utilization.csv")
async def export_utilization_csv(
    dimension: str = Query("user", pattern="^(department|group|manager|user)$"),
    days: int = 30,
):
    rows = await dashboard_breakdown(dimension=dimension, days=days)
    flat = [
        {
            "dimension": dimension,
            "name": r["name"],
            "email": r.get("email") or "",
            "tokens": r["tokens"],
            "input_tokens": r["input_tokens"],
            "output_tokens": r["output_tokens"],
            "cost_usd": r["cost_usd"],
            "events": r["events"],
            "user_count": r["user_count"],
        }
        for r in rows
    ]
    return _csv_response(flat, f"utilization-{dimension}-{days}d.csv")


@api.get("/export/budgets.csv")
async def export_budgets_csv():
    budgets = await list_budgets()
    flat = [
        {
            "group": b.get("scope_name"),
            "department": b.get("department_name"),
            "manager": b.get("manager_name"),
            "manager_email": b.get("manager_email"),
            "limit_usd": b["limit_usd"],
            "spent_usd": b["spent_usd"],
            "remaining_usd": b["remaining_usd"],
            "pct_used": b["pct_used"],
            "status": b["status"],
            "period": b.get("period"),
        }
        for b in budgets
    ]
    return _csv_response(flat, "budgets-snapshot.csv")


@api.get("/export/events.csv")
async def export_events_csv(limit: int = 500, source: str | None = None):
    docs = await recent_events(limit=limit, source=source)
    flat = [
        {
            "timestamp": d["timestamp"],
            "source": d["source"],
            "user_name": d.get("user_name") or "",
            "user_email": d.get("user_email") or "",
            "department": d.get("department_name") or "",
            "group": d.get("group_name") or "",
            "model": d.get("model"),
            "input_tokens": d.get("input_tokens", 0),
            "output_tokens": d.get("output_tokens", 0),
            "cache_read_tokens": d.get("cache_read_tokens", 0),
            "cache_creation_tokens": d.get("cache_creation_tokens", 0),
            "total_tokens": d.get("total_tokens", 0),
            "cost_usd": d.get("cost_usd", 0),
            "session_id": d.get("session_id"),
        }
        for d in docs
    ]
    return _csv_response(flat, "events.csv")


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
    await db.budgets.delete_many({})
    await db.budget_requests.delete_many({})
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

    # auto-start live OTEL simulator for the demo
    if os.environ.get("DISABLE_SIM", "").lower() not in ("1", "true", "yes"):
        _simulator_state["enabled"] = True
        _simulator_state["task"] = asyncio.create_task(_simulator_loop())

    # daily Anthropic Admin pull at 02:00 UTC
    _scheduler_state["task"] = asyncio.create_task(_daily_scheduler())


@app.on_event("shutdown")
async def on_shutdown():
    _simulator_state["enabled"] = False
    if _simulator_state.get("task"):
        _simulator_state["task"].cancel()
    if _scheduler_state.get("task"):
        _scheduler_state["task"].cancel()
    client.close()


app.include_router(api)

app.add_middleware(
    CORSMiddleware,
    allow_credentials=True,
    allow_origins=os.environ.get("CORS_ORIGINS", "*").split(","),
    allow_methods=["*"],
    allow_headers=["*"],
)
